"""LLM provider layer (Task 5c).

One interface, three providers:
  gemini  Google Gemini through the google-genai SDK (requirements-llm.txt)
  ollama  a local Ollama server over HTTP (standard library only); the model
          is pinned by digest and checked before every use
  fake    deterministic, for tests and dry runs; it never reads the network

Model names come from config/llm.json, never from code. Every request is
temperature 0, one candidate, no tools (function calling disabled), JSON
output with a schema.

LLMClient.call():
  1. Replay: for each model of the profile's chain, the prompt is built for
     that model's token budget and hashed with the provider, model, params,
     system prompt and schema. If tg.llm_calls holds a successful row with
     that hash, it is returned and a 'replayed' row is recorded; nothing is
     sent. --force skips this step.
  2. Send, in chain order: a model at its daily cap is refused (recorded,
     with a clear message) and the next model is tried as a fallback; a
     prompt that cannot be fitted to the budget is refused the same way; a
     429 is retried with backoff (bounded), then the next model is tried.
     Every attempt is recorded (append-only), with its tokens, latency,
     fallback flag and error.
  3. If every model refuses or fails: AllModelsFailed, with every reason.

The API key is read from the environment or .env (GEMINI_API_KEY) and
never printed, logged, put in a prompt or stored: every string recorded or
raised passes through scrub(), and a prompt that contains the key is
refused before sending.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import random
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from ticketgate.config import load_dotenv
from ticketgate.db import PROJECT_ROOT

CONFIG_PATH = os.path.join(PROJECT_ROOT, "config", "llm.json")
REDACTED = "[REDACTED]"


class LLMError(Exception):
    pass


class RateLimited(LLMError):
    def __init__(self, msg: str, retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


class TransientError(LLMError):
    pass


class ProviderError(LLMError):
    pass


class AllModelsFailed(LLMError):
    def __init__(self, reasons: list[str]):
        super().__init__("every model of the chain refused or failed: " + " | ".join(reasons))
        self.reasons = reasons


def load_config(path: str | None = None) -> dict:
    with open(path or CONFIG_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def api_key(name: str = "GEMINI_API_KEY") -> str | None:
    if name in os.environ and os.environ[name]:
        return os.environ[name]
    env = load_dotenv(os.path.join(PROJECT_ROOT, ".env"))
    return env[name] if name in env and env[name] else None


# model settings that cannot change a reply; any other setting, also a new one, makes it a different request
NOT_IN_REQUEST = frozenset({
    "provider", "model_id", "display_name", "free_tier_daily_limit", "daily_cap", "input_token_limit", "prompt_token_budget",
    "vision", "keep_alive", "token_count", "details", "licence", "licence_sha256", "weights_bytes"})


@dataclass
class ModelSpec:
    key: str
    provider: str
    model_id: str
    cfg: dict

    def opt(self, name: str, default=None):
        return self.cfg[name] if name in self.cfg else default


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

class GeminiProvider:
    name = "gemini"

    def __init__(self, key: str):
        if not key:
            raise ProviderError("GEMINI_API_KEY is not set")
        from google import genai
        from google.genai import types
        self._key = key
        self._client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=120_000))
        self.count_requests = 0

    def secrets(self) -> list[str]:
        return [self._key]

    def count_tokens(self, spec: ModelSpec, system: str, prompt: str) -> int:
        from google.genai import types
        self.count_requests += 1
        try:
            r = self._client.models.count_tokens(
                model=spec.model_id,
                contents=system + "\n\n" + prompt,
                config=types.CountTokensConfig(http_options=types.HttpOptions(timeout=30_000)),
            )
        except Exception as exc:  # noqa: BLE001
            raise _gemini_error(exc) from None
        return int(r.total_tokens)

    def generate(self, spec: ModelSpec, system: str, prompt: str, schema: dict, params: dict,
                 images: list | None = None) -> dict:
        from google.genai import types
        conf = types.GenerateContentConfig(
            system_instruction=system, temperature=params["temperature"],
            candidate_count=params["candidate_count"], seed=params["seed"],
            max_output_tokens=spec.opt("max_output_tokens"),
            response_mime_type="application/json", response_json_schema=schema, tools=None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            http_options=types.HttpOptions(timeout=120_000))
        try:
            contents = prompt
            if images:
                contents = [types.Part.from_bytes(data=data, mime_type=mime) for mime, data in images] + [prompt]
            resp = self._client.models.generate_content(model=spec.model_id, contents=contents, config=conf)
        except Exception as exc:  # noqa: BLE001
            raise _gemini_error(exc) from None
        u = resp.usage_metadata
        finish = None
        if resp.candidates:
            finish = str(resp.candidates[0].finish_reason)
        text = resp.text
        if not text or not text.strip():
            raise ProviderError(f"empty response (finish reason {finish})")
        return {"text": text, "tokens_in": u.prompt_token_count if u else None,
                "tokens_out": u.candidates_token_count if u else None,
                "tokens_thinking": u.thoughts_token_count if u else None, "finish": finish}


def _gemini_error(exc: Exception) -> LLMError:
    from google.genai import errors
    if isinstance(exc, errors.APIError):
        code = exc.code
        msg = f"HTTP {code}: {exc.message if hasattr(exc, 'message') else ''}"[:600]
        if code == 429:
            return RateLimited(msg, _retry_delay(exc))
        if code in (500, 502, 503, 504):
            return TransientError(msg)
        return ProviderError(msg)
    return TransientError(f"{type(exc).__name__}: {exc}"[:600])


def _retry_delay(exc) -> float | None:
    """The 'retryDelay' a 429 carries in its details, e.g. '17s'."""
    try:
        details = exc.details["error"]["details"] if isinstance(exc.details, dict) else []
    except (KeyError, TypeError):
        return None
    for d in details or []:
        if isinstance(d, dict) and "retryDelay" in d:
            v = str(d["retryDelay"]).rstrip("s")
            try:
                return float(v)
            except ValueError:
                return None
    return None


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")
        self.count_requests = 0

    def secrets(self) -> list[str]:
        return []

    def _req(self, path: str, body: dict | None, timeout: float) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise ProviderError(f"ollama HTTP {e.code}: {e.read()[:300]!r}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise TransientError(f"ollama unreachable: {e}") from None

    def check_digest(self, spec: ModelSpec) -> str:
        """Fail closed unless the model is listed with the pinned manifest
        digest, can actually be loaded (/api/show: a listed model whose
        weights blob is missing is refused there), and, when a licence pin is
        configured, its licence text hashes to the pinned value."""
        tags = self._req("/api/tags", None, 10)
        found = [m for m in tags["models"] if m["name"] == spec.model_id]
        if not found:
            raise ProviderError(f"ollama model {spec.model_id} is not installed")
        if found[0]["digest"] != spec.opt("digest"):
            raise ProviderError(f"ollama model {spec.model_id} digest {found[0]['digest'][:12]} "
                                f"does not match the pinned digest")
        try:
            show = self._req("/api/show", {"model": spec.model_id}, 30)
        except ProviderError as exc:
            raise ProviderError(f"ollama model {spec.model_id} is listed but cannot be loaded "
                                f"(weights missing or damaged?): {exc}") from None
        pin = spec.opt("licence_sha256")
        if pin is not None:
            lic = show["license"] if "license" in show else None
            got = sha256_text(lic) if isinstance(lic, str) else None
            if got != pin:
                raise ProviderError(f"ollama model {spec.model_id} licence text does not match the pinned "
                                    f"hash ({(got or 'none')[:12]})")
        return found[0]["digest"]

    def count_tokens(self, spec: ModelSpec, system: str, prompt: str) -> int:
        return math.ceil(len(system + "\n\n" + prompt) / 3)

    def generate(self, spec: ModelSpec, system: str, prompt: str, schema: dict, params: dict,
                 images: list | None = None) -> dict:
        if images:
            raise ProviderError("image input is not supported for this provider")
        self.check_digest(spec)
        body = {"model": spec.model_id, "stream": False, "format": schema,
                "keep_alive": spec.opt("keep_alive", "5m"),
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "options": {"temperature": params["temperature"], "seed": params["seed"],
                            "num_ctx": spec.opt("num_ctx"), "num_predict": spec.opt("max_output_tokens")}}
        r = self._req("/api/chat", body, 1800)
        return {"text": r["message"]["content"], "tokens_in": r["prompt_eval_count"] if "prompt_eval_count" in r else None,
                "tokens_out": r["eval_count"] if "eval_count" in r else None, "tokens_thinking": None,
                "finish": r["done_reason"] if "done_reason" in r else None}


class FakeProvider:
    """Deterministic. `responder(purpose, system, prompt, schema) -> str`;
    by default ticketgate.answer.fake_responder (generic rules over the JSON
    data block of the prompt). `script` (a list) overrides it call by call,
    for tests; an item may be an exception to raise."""
    name = "fake"

    def __init__(self, responder=None, script: list | None = None, secret: str | None = None):
        self.responder = responder
        self.script = list(script) if script is not None else None
        self.count_requests = 0
        self.sent: list[dict] = []
        self._secret = secret

    def secrets(self) -> list[str]:
        return [self._secret] if self._secret else []

    def count_tokens(self, spec: ModelSpec, system: str, prompt: str) -> int:
        return len((system + " " + prompt).split()) + 2

    def generate(self, spec: ModelSpec, system: str, prompt: str, schema: dict, params: dict,
                 images: list | None = None) -> dict:
        self.sent.append({"system": system, "prompt": prompt, "schema": schema, "params": params,
                          "images": [(m, hashlib.sha256(d).hexdigest()) for m, d in (images or [])]})
        if self.script is not None:
            if not self.script:
                raise ProviderError("fake script exhausted")
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            text = item if isinstance(item, str) else json.dumps(item)
        else:
            responder = self.responder
            if responder is None:
                from ticketgate.answer import fake_responder as responder
            text = responder(_purpose_of(prompt), system, prompt, schema)
        return {"text": text, "tokens_in": self.count_tokens(spec, system, prompt),
                "tokens_out": len(text.split()), "tokens_thinking": None, "finish": "STOP"}


class ReplayOnlyProvider:
    """Replay-only mode: no network, no key. Token counts come only from
    recorded calls of the ticket with the same prompt (system + prompt hash);
    generate is refused."""
    name = "replay-only"

    def __init__(self, conn, user_id: str, ticket_id: str):
        self.conn, self.user_id, self.ticket_id = conn, user_id, ticket_id

    def secrets(self) -> list[str]:
        return []

    def count_tokens(self, spec: ModelSpec, system: str, prompt: str) -> int:
        h = sha256_text(system + "\n\n" + prompt)
        row = self.conn.execute(
            "SELECT tokens_counted FROM tg.read_llm_calls(%s, %s) WHERE prompt_sha256 = %s AND model = %s "
            "AND provider = %s AND outcome = 'ok' AND tokens_counted IS NOT NULL ORDER BY created_at LIMIT 1",
            (self.user_id, uuid.UUID(self.ticket_id), h, spec.model_id, spec.provider)).fetchone()
        if row is None:
            raise ProviderError(f"replay-only: no recorded call for this prompt (prompt_sha256 {h[:16]}); "
                                "a live token count would be needed, none made")
        return int(row[0])

    def generate(self, *a, **k) -> dict:
        raise ProviderError("replay-only: generate refused (no recorded call)")


def _purpose_of(prompt: str) -> str:
    first = prompt.split("\n", 1)[0]
    return first.split(":", 1)[1].strip() if first.startswith("TASK:") else ""


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

@dataclass
class LLMResult:
    text: str
    call_id: str
    provider: str
    model: str
    model_key: str
    replayed: bool
    fallback: bool
    fallback_reasons: list[str]
    tokens_in: int | None
    tokens_out: int | None
    tokens_thinking: int | None
    tokens_counted: int | None
    prompt_meta: dict
    prompt_bytes: int


@dataclass
class Disclosure:
    calls_sent: int = 0
    calls_replayed: int = 0
    calls_refused: int = 0
    calls_failed: int = 0
    count_token_requests: int = 0
    bytes_sent: int = 0
    images_sent: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_thinking: int = 0
    models: dict = field(default_factory=dict)
    chunk_ids_sent: set = field(default_factory=set)
    rows: list = field(default_factory=list)


class LLMClient:
    def __init__(self, conn, *, user_id: str, ticket_id: str, profile: str,
                 config: dict | None = None, providers: dict | None = None,
                 force: bool = False, sleep=time.sleep, now=None, no_fallback: bool = False,
                 replay_only: bool = False):
        self.conn, self.user_id, self.ticket_id = conn, user_id, ticket_id
        self.cfg = config or load_config()
        if profile not in self.cfg["profiles"]:
            raise LLMError(f"unknown profile {profile!r}; known: {sorted(self.cfg['profiles'])}")
        self.profile = profile
        self.no_fallback = no_fallback      # only the profile's first model; a failure is reported, not replaced
        self.force = force
        self.replay_only = replay_only      # no network, no key: recorded calls only
        if replay_only and force:
            raise LLMError("replay-only and force exclude each other")
        self.sleep = sleep
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._providers = dict(providers or {})
        self.params = dict(self.cfg["params"])
        self.disclosure = Disclosure()
        self._count_cache: dict[str, int] = {}
        self._exhausted_models: set[str] = set()

    # --- configuration -----------------------------------------------------
    def chain(self) -> list[ModelSpec]:
        out = []
        keys = self.cfg["profiles"][self.profile]["chain"]
        for key in keys[:1] if self.no_fallback else keys:
            m = self.cfg["models"][key]
            out.append(ModelSpec(key=key, provider=m["provider"], model_id=m["model_id"], cfg=m))
        return out

    def provider(self, spec: ModelSpec):
        if self.replay_only:
            if "replay-only" not in self._providers:
                self._providers["replay-only"] = ReplayOnlyProvider(self.conn, self.user_id, self.ticket_id)
            return self._providers["replay-only"]
        if spec.provider not in self._providers:
            if spec.provider == "gemini":
                self._providers["gemini"] = GeminiProvider(api_key())
            elif spec.provider == "ollama":
                self._providers["ollama"] = OllamaProvider(self.cfg["ollama_base_url"])
            elif spec.provider == "fake":
                self._providers["fake"] = FakeProvider()
            else:
                raise LLMError(f"unknown provider {spec.provider!r}")
        return self._providers[spec.provider]

    def secrets(self) -> list[str]:
        out = []
        for p in self._providers.values():
            out += [s for s in p.secrets() if s]
        if self.replay_only:
            return out
        k = api_key()
        if k:
            out.append(k)
        return out

    def scrub(self, s: str | None) -> str | None:
        if s is None:
            return None
        for k in self.secrets():
            s = s.replace(k, REDACTED)
        return s

    def quota_day_start(self) -> dt.datetime:
        tz = ZoneInfo(self.cfg["quota_day_timezone"])
        local = self.now().astimezone(tz)
        return local.replace(hour=0, minute=0, second=0, microsecond=0)

    def sent_today(self, spec: ModelSpec) -> int:
        return int(self.conn.execute("SELECT tg.llm_calls_sent_since(%s, %s)",
                                     (spec.model_id, self.quota_day_start())).fetchone()[0])

    def request_sha256(self, spec: ModelSpec, system: str, prompt: str, schema: dict,
                       params: dict | None = None, *, settings: bool = True) -> str:
        """settings=False: the hash of calls stored before the model's settings were part of it."""
        req = {"provider": spec.provider, "model": spec.model_id,
               "params": params if params is not None else self.params,
               "system": system, "prompt": prompt, "schema": schema}
        if settings:
            req["settings"] = {k: v for k, v in spec.cfg.items()
                               if k not in NOT_IN_REQUEST and not k.endswith("_note")}
        return sha256_text(canonical(req))

    def _find_replay(self, spec: ModelSpec, system: str, prompt: str, schema: dict, params: dict):
        """The stored reply to this request. Replay-only, which reproduces old runs, also takes one stored before
        the settings were part of the hash; otherwise such a call is sent again."""
        for settings in (True, False) if self.replay_only else (True,):
            row = self.conn.execute(
                "SELECT call_id, response, tokens_in, tokens_out, tokens_thinking "
                "FROM tg.find_llm_replay(%s, %s, %s)",
                (self.user_id, uuid.UUID(self.ticket_id),
                 self.request_sha256(spec, system, prompt, schema, params, settings=settings))).fetchone()
            if row is not None:
                return row
        return None

    # --- records -----------------------------------------------------------
    def _record(self, *, spec: ModelSpec, purpose: str, system: str, prompt: str, schema: dict,
                req: str, outcome: str, sent: bool, attempt: int = 1, response: str | None = None,
                tokens: dict | None = None, counted: int | None = None, latency_ms: int | None = None,
                fallback: bool = False, fallback_reason: str | None = None,
                replay_of: str | None = None, error: str | None = None,
                params: dict | None = None) -> str:
        cid = str(uuid.uuid4())
        tokens = tokens or {}
        response = self.scrub(response)
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO tg.llm_calls (call_id, ticket_id, created_by, purpose, provider, model, "
                "params, request_sha256, prompt_sha256, system_prompt, prompt, response_schema, response, "
                "response_sha256, tokens_counted, tokens_in, tokens_out, tokens_thinking, latency_ms, "
                "attempt, sent, outcome, fallback, fallback_reason, replay_of, error) VALUES "
                "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (uuid.UUID(cid), uuid.UUID(self.ticket_id), self.user_id, purpose, spec.provider,
                 spec.model_id, Jsonb(params if params is not None else self.params), req, sha256_text(system + "\n\n" + prompt),
                 self.scrub(system), self.scrub(prompt), Jsonb(schema), response,
                 sha256_text(response) if response is not None else None, counted,
                 tokens["tokens_in"] if "tokens_in" in tokens else None,
                 tokens["tokens_out"] if "tokens_out" in tokens else None,
                 tokens["tokens_thinking"] if "tokens_thinking" in tokens else None,
                 latency_ms, attempt, sent, outcome, fallback, self.scrub(fallback_reason),
                 uuid.UUID(replay_of) if replay_of else None, self.scrub(error)))
        self.disclosure.rows.append({"call_id": cid, "purpose": purpose, "provider": spec.provider,
                                     "model": spec.model_id, "outcome": outcome, "sent": sent,
                                     "fallback": fallback, "attempt": attempt})
        return cid

    def _count(self, spec: ModelSpec, system: str, text: str) -> int:
        key = spec.key + ":" + sha256_text(system + "\x00" + text)
        if key in self._count_cache:
            return self._count_cache[key]
        if spec.provider == "gemini" and not self.replay_only:
            if not self.force:
                h = sha256_text(system + "\n\n" + text)
                row = self.conn.execute(
                    "SELECT tokens_counted FROM tg.read_llm_calls(%s, %s) WHERE prompt_sha256 = %s "
                    "AND model = %s AND provider = %s AND outcome = 'ok' AND tokens_counted IS NOT NULL "
                    "ORDER BY created_at LIMIT 1",
                    (self.user_id, uuid.UUID(self.ticket_id), h, spec.model_id, spec.provider)).fetchone()
                if row is not None:
                    self._count_cache[key] = int(row[0])
                    return self._count_cache[key]
            budget = spec.opt("prompt_token_budget")
            local_est = math.ceil(len(system + "\n\n" + text) / 3)
            if budget is not None and local_est < 0.75 * int(budget):
                self._count_cache[key] = local_est
                return local_est
        prov = self.provider(spec)
        max_retries = int(self.cfg["retry"]["max_retries"])
        waits = self.cfg["retry"]["backoff_seconds"]
        max_wait = self.cfg["retry"]["max_wait_seconds"]
        for attempt in range(1, max_retries + 2):
            if spec.provider == "gemini" and not self.replay_only:
                self.disclosure.count_token_requests += 1
            try:
                n = int(prov.count_tokens(spec, system, text))
                self._count_cache[key] = n
                return n
            except (RateLimited, TransientError) as exc:
                if attempt <= max_retries:
                    base_w = waits[min(attempt - 1, len(waits) - 1)]
                    w = random.uniform(0.5 * base_w, 1.5 * base_w)
                    if isinstance(exc, RateLimited) and exc.retry_after:
                        w = max(w, exc.retry_after)
                    self.sleep(min(w, max_wait))
                    continue
                raise

    def _params_for(self, images: list | None = None) -> dict:
        params = dict(self.params)
        if images:
            params["images"] = [{"mime": m, "sha256": hashlib.sha256(d).hexdigest(), "bytes": len(d)}
                                for m, d in images]
        return params

    def has_replay(self, system: str, schema: dict, prompt: str, *,
                   images: list | None = None, require: str | None = None) -> bool:
        if self.force:
            return False
        chain = [s for s in self.chain() if require is None or s.opt(require) is True]
        params = self._params_for(images)
        for spec in chain:
            if self._find_replay(spec, system, prompt, schema, params) is not None:
                return True
        return False

    # --- the call ------------------------------------------------------------
    def call(self, purpose: str, system: str, schema: dict, make_prompt, *,
             images: list | None = None, require: str | None = None) -> LLMResult:
        """make_prompt(budget_tokens, count_fn, spec) -> (prompt, meta) or (None, meta)
        when the prompt cannot be fitted to the budget. meta['chunk_ids'] lists
        the chunk ids the prompt carries (for the disclosure).
        images: [(mime, bytes)] sent with the prompt; their sha256 and size go
        into the request hash and the record (the bytes are not stored).
        require: a model capability from the config (for example "vision");
        models of the profile without it are skipped."""
        chain = [s for s in self.chain() if require is None or s.opt(require) is True]
        if not chain:
            raise AllModelsFailed([f"no model in profile {self.profile!r} has the capability {require!r}"])
        params = self._params_for(images)
        built: list[tuple[ModelSpec, str | None, dict, str | None]] = []
        reasons: list[str] = []

        def _build_for(spec: ModelSpec):
            try:
                prompt, meta = make_prompt(int(spec.opt("prompt_token_budget")),
                                           lambda text, _s=spec: self._count(_s, system, text), spec)
            except LLMError as exc:
                reasons.append(f"{spec.key}: could not count tokens ({self.scrub(str(exc))})")
                return None, {}, None
            req = self.request_sha256(spec, system, prompt, schema, params) if prompt is not None else None
            if prompt is None and "reason" in meta:
                reasons.append(f"{spec.key}: {meta['reason']}")
                self.disclosure.calls_refused += 1
            return prompt, meta, req

        # 1. replay (in chain order; return on first hit before counting later models)
        if not self.force:
            for i, spec in enumerate(chain):
                prompt, meta, req = _build_for(spec)
                built.append((spec, prompt, meta, req))
                if req is None:
                    continue
                row = self._find_replay(spec, system, prompt, schema, params)
                if row is not None:
                    cid = self._record(params=params, spec=spec, purpose=purpose, system=system, prompt=prompt,
                                       schema=schema, req=req, outcome="replayed", sent=False,
                                       replay_of=str(row[0]), fallback=i > 0,
                                       fallback_reason="; ".join(reasons) if i > 0 else None,
                                       counted=meta["tokens_counted"] if "tokens_counted" in meta else None)
                    self.disclosure.calls_replayed += 1
                    return self._result(row[1], cid, spec, True, i > 0, reasons, meta, prompt, system,
                                        {"tokens_in": row[2], "tokens_out": row[3], "tokens_thinking": row[4]})
            if self.replay_only:
                raise AllModelsFailed(reasons + ["replay-only: no recorded call for this request; nothing sent"])
        # 2. send
        for i, spec in enumerate(chain):
            if spec.key in self._exhausted_models:
                reasons.append(f"{spec.key}: daily quota exhausted earlier in this run")
                continue
            if not self.force:
                _, prompt, meta, req = built[i]
            else:
                prompt, meta, req = _build_for(spec)
            fb = i > 0
            fb_reason = "; ".join(reasons) if fb else None
            if req is None:
                continue
            for k in self.secrets():
                if k and k in prompt + system:
                    raise LLMError("the prompt contains the API key; refusing to send")
            counted = meta["tokens_counted"] if "tokens_counted" in meta else None
            max_retries = int(self.cfg["retry"]["max_retries"])
            empty_retried = False
            for attempt in range(1, max_retries + 2):
                used = self.sent_today(spec)
                cap = int(spec.opt("daily_cap"))
                if used >= cap:
                    msg = (f"daily cap reached for {spec.model_id}: {used} calls sent since "
                           f"{self.quota_day_start().isoformat()} (cap {cap}, free-tier limit "
                           f"{spec.opt('free_tier_daily_limit')}); not sent")
                    self._record(params=params, spec=spec, purpose=purpose, system=system, prompt=prompt, schema=schema,
                                 req=req, outcome="refused_cap", sent=False, attempt=attempt,
                                 counted=counted, fallback=fb, fallback_reason=fb_reason, error=msg)
                    reasons.append(f"{spec.key}: {msg}")
                    self.disclosure.calls_refused += 1
                    break
                prov = self.provider(spec)
                t0 = time.perf_counter()
                try:
                    out = prov.generate(spec, system, prompt, schema, self.params, images=images)
                except (RateLimited, TransientError) as exc:
                    ms = int((time.perf_counter() - t0) * 1000)
                    kind = "rate_limited" if isinstance(exc, RateLimited) else "error"
                    err_txt = self.scrub(str(exc))
                    self._record(params=params, spec=spec, purpose=purpose, system=system, prompt=prompt, schema=schema,
                                 req=req, outcome=kind, sent=False, attempt=attempt, counted=counted,
                                 latency_ms=ms, fallback=fb, fallback_reason=fb_reason,
                                 error=err_txt)
                    self.disclosure.calls_failed += 1
                    self._account_sent(spec, system, prompt, meta, images=images)
                    # the provider opens with the same sentence for its limit per minute, which passes by itself
                    said = str(exc).lower()
                    daily_exhausted = (isinstance(exc, RateLimited) and "exceeded your current quota" in said
                                       and "per minute" not in said)
                    if daily_exhausted:
                        self._exhausted_models.add(spec.key)
                        reasons.append(f"{spec.key}: rate_limited (daily quota exhausted: {err_txt})")
                        break
                    if attempt <= max_retries:
                        waits = self.cfg["retry"]["backoff_seconds"]
                        base_w = waits[min(attempt - 1, len(waits) - 1)]
                        w = random.uniform(0.5 * base_w, 1.5 * base_w)
                        if isinstance(exc, RateLimited) and exc.retry_after:
                            w = max(w, exc.retry_after)
                        self.sleep(min(w, self.cfg["retry"]["max_wait_seconds"]))
                        continue
                    reasons.append(f"{spec.key}: {kind} after {attempt} attempts ({self.scrub(str(exc))[:200]})")
                    break
                except ProviderError as exc:
                    ms = int((time.perf_counter() - t0) * 1000)
                    is_empty = "empty response" in str(exc).lower()
                    can_retry = is_empty and not empty_retried and attempt <= max_retries
                    self._record(params=params, spec=spec, purpose=purpose, system=system, prompt=prompt, schema=schema,
                                 req=req, outcome="error", sent=not can_retry, attempt=attempt, counted=counted,
                                 latency_ms=ms, fallback=fb, fallback_reason=fb_reason,
                                 error=self.scrub(str(exc)))
                    self.disclosure.calls_failed += 1
                    self._account_sent(spec, system, prompt, meta, images=images)
                    if can_retry:
                        empty_retried = True
                        waits = self.cfg["retry"]["backoff_seconds"]
                        w = random.uniform(0.5 * waits[0], 1.5 * waits[0])
                        self.sleep(min(w, self.cfg["retry"]["max_wait_seconds"]))
                        continue
                    reasons.append(f"{spec.key}: {self.scrub(str(exc))[:200]}")
                    break
                ms = int((time.perf_counter() - t0) * 1000)
                cid = self._record(params=params, spec=spec, purpose=purpose, system=system, prompt=prompt, schema=schema,
                                   req=req, outcome="ok", sent=True, attempt=attempt, response=out["text"],
                                   tokens=out, counted=counted, latency_ms=ms, fallback=fb,
                                   fallback_reason=fb_reason)
                self.disclosure.calls_sent += 1
                self._account_sent(spec, system, prompt, meta, images=images)
                for k in ("tokens_in", "tokens_out", "tokens_thinking"):
                    if out[k]:
                        setattr(self.disclosure, k, getattr(self.disclosure, k) + int(out[k]))
                return self._result(self.scrub(out["text"]), cid, spec, False, fb, reasons, meta, prompt,
                                    system, out)
        raise AllModelsFailed(reasons)

    def _account_sent(self, spec: ModelSpec, system: str, prompt: str, meta: dict,
                      images: list | None = None) -> None:
        d = self.disclosure
        d.bytes_sent += len((system + prompt).encode("utf-8"))
        if "image_bytes" in meta:
            d.bytes_sent += int(meta["image_bytes"])
            d.images_sent += 1
        elif images:
            d.bytes_sent += sum(len(data) for _, data in images)
            d.images_sent += len(images)
        key = f"{spec.provider}:{spec.model_id}"
        d.models[key] = d.models[key] + 1 if key in d.models else 1
        if "chunk_ids" in meta:
            d.chunk_ids_sent |= set(meta["chunk_ids"])

    def _result(self, text, cid, spec, replayed, fallback, reasons, meta, prompt, system, tok) -> LLMResult:
        return LLMResult(text=text, call_id=cid, provider=spec.provider, model=spec.model_id,
                         model_key=spec.key, replayed=replayed, fallback=fallback,
                         fallback_reasons=list(reasons) if fallback else [],
                         tokens_in=tok["tokens_in"] if "tokens_in" in tok else None,
                         tokens_out=tok["tokens_out"] if "tokens_out" in tok else None,
                         tokens_thinking=tok["tokens_thinking"] if "tokens_thinking" in tok else None,
                         tokens_counted=meta["tokens_counted"] if "tokens_counted" in meta else None,
                         prompt_meta=meta, prompt_bytes=len((system + prompt).encode("utf-8")))

    def disclosure_record(self) -> dict:
        d = self.disclosure
        gem = [s for s in self.chain() if s.provider == "gemini"]
        return {"profile": self.profile, "chain": [f"{s.provider}:{s.model_id}" for s in self.chain()],
                "calls_sent": d.calls_sent, "calls_replayed": d.calls_replayed,
                "calls_refused": d.calls_refused, "calls_failed_attempts": d.calls_failed,
                "count_token_requests": d.count_token_requests, "bytes_sent": d.bytes_sent,
                "images_sent": d.images_sent,
                "tokens_in": d.tokens_in, "tokens_out": d.tokens_out, "tokens_thinking": d.tokens_thinking,
                "models_used": d.models, "chunk_ids_sent": sorted(d.chunk_ids_sent),
                "n_chunk_ids_sent": len(d.chunk_ids_sent),
                "free_tier_note": self.cfg["free_tier_note"] if gem else None,
                "models_considered_and_rejected": [
                    {k: r[k] for k in ("provider", "model_id", "licence", "decision") if k in r}
                    for r in (self.cfg["rejected_models"] if "rejected_models" in self.cfg else [])],
                "cost": 0, "cost_note": self.cfg["cost_note"], "attempts": d.rows}
