"""Messages for an upload that was seen before (task 7 review fixes).

Kept apart from app.py so it can be tested on its own (app.py runs the
whole dashboard when imported)."""

from __future__ import annotations

import streamlit as st

import core as C


def upload_check_messages(chk: dict, running: bool, start) -> None:
    """What the duplicate check found (store.find_uploads). The exact same
    file is not started again unless the user asks; the same Message-ID with
    different content is a new ticket, with a note."""
    found = chk["found"]
    if "error" in found:
        st.warning("Could not check whether this email was uploaded before "
                   f"({C.scrub(str(found['error']))}); it was processed as a new ticket.")
        return
    same = found["same_bytes"]
    if same:
        e = same[0]
        more = f" (and {len(same) - 1} earlier time(s))" if len(same) > 1 else ""
        rules = ("It was checked under the current security rules; its answers are under Runs."
                 if e["gate_rules_current"] else
                 "It was checked under older security rules, so its lanes may differ from what the "
                 "current rules would give. You can check it again as a new ticket.")
        st.warning(f"This email was already uploaded: ticket {e['ticket_id']}, {e['created_at']}, "
                   f"lane {e['lane'] or 'none'}{more}. It is the exact same file (same SHA-256). {rules}")
        if st.button("Check it again as a new ticket", key="up_again", disabled=running):
            if start(chk["sha"], chk["name"], chk["size"]):
                del st.session_state["upload_check"]
                st.rerun()
    for e in found["same_message_id"][:3]:
        st.info(f"An email with the same Message-ID was uploaded before (ticket {e['ticket_id']}, "
                f"{e['created_at']}), but its content is different (for example another attachment), "
                "so this one is a new ticket.")
