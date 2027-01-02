-- 013: calls to a model on a server of our own (provider 'server') are recorded like the others.
--
-- Same freeze handling as 005: the event-trigger freeze is switched off for
-- this transaction only, as the migration superuser.

SET LOCAL event_triggers = off;
SET LOCAL ROLE tg_owner;

ALTER TABLE tg.llm_calls DROP CONSTRAINT llm_calls_provider_check;
ALTER TABLE tg.llm_calls ADD CONSTRAINT llm_calls_provider_check
    CHECK (provider IN ('gemini', 'ollama', 'server', 'fake'));

RESET ROLE;
