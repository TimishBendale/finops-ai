"""AI chat assistant."""

import streamlit as st

from frontend.components import charts
from frontend.components.approvals import decision_buttons
from frontend.components.ui import MIME, api_errors, confirm, data_table, page_header
from frontend.services import api_client as api
from frontend.utils.formatting import nice_date, safe_markdown
from frontend.utils.session import can

SUGGESTIONS = [
    "What is my total outstanding balance?",
    "Show overdue invoices, identify the three customers who owe the most, and draft payment reminders.",
    "Predict my cash flow for the next 30 days.",
    "Which invoices should I prioritize collecting?",
    "What if expenses increase by 20%?",
    "Which customers consistently pay late?",
    "Compare this month with last month.",
    "Identify duplicate payments.",
    "Give me a complete financial summary.",
]


def render_approval(item: dict, key: str, waiting: dict[int, dict]) -> None:
    """Approval card inside the conversation; the Approval Center shows the evidence."""
    with st.container(border=True):
        st.markdown(f"**Approval needed:** {safe_markdown(item['summary'])}")
        if item["id"] not in waiting:
            st.caption("This request has been decided or has expired. See the Approval Center for the history.")
        else:
            decision_buttons(waiting[item["id"]], key)  # current state, not the one stored with the answer


def render_work(data: dict, key: str) -> None:
    """Sources behind the figures, and what each agent did. Shows no prompts or model reasoning."""
    engine = data["provider"] if data.get("mode") == "llm" else "Demo Mode (rule-based)"
    if data.get("evidence"):
        with st.expander("Sources and calculations"):
            for entry in data["evidence"]:
                facts = [f"**{entry['source']}**", entry["calculation"]]
                if entry["period"]:
                    facts.append(f"Period: {entry['period']}.")
                if entry["records"] is not None:
                    facts.append(f"Records: {entry['records']}.")
                if entry["references"]:
                    more = f" and {entry['more_references']} more" if entry["more_references"] else ""
                    facts.append(f"References: {', '.join(entry['references'])}{more}.")
                st.markdown(safe_markdown("- " + " ".join(facts)))
    if data.get("trace"):
        with st.expander(f"Agent activity - {engine}"):
            rows = [
                {
                    "step": number,
                    "agent": entry.get("agent", entry["node"]).replace("_", " ").capitalize(),
                    "tool": entry.get("tool", ""),
                    "status": entry.get("status", "Completed"),
                    "records": "" if entry.get("records") is None else str(entry["records"]),
                    "ms": str(entry.get("ms", "")),
                    "detail": entry["detail"],
                }
                for number, entry in enumerate(data["trace"], start=1)
            ]
            columns = {
                "step": "Step",
                "agent": "Agent",
                "tool": "Tool",
                "status": "Status",
                "records": "Records",
                "ms": "Time (ms)",
                "detail": "Result",
            }
            data_table(rows, columns, status="status", wide="tool", key=key)


def render_answer(message: dict, index: int, waiting: dict[int, dict]) -> None:
    """Text, charts, tables, downloads, approvals and the agent trace."""
    st.markdown(safe_markdown(message["content"]))
    data = message["payload"]
    for warning in data.get("warnings", []):
        st.warning(warning)
    for n, spec in enumerate(data.get("charts", [])):
        charts.render_spec(spec, f"chart-{index}-{n}")
    for n, spec in enumerate(data.get("tables", [])):
        charts.render_table(spec, f"table-{index}-{n}")
    for n, item in enumerate(data.get("downloads", [])):
        st.caption(f"Download: {item['label']}")
        for column, fmt in zip(st.columns(6), ("pdf", "xlsx", "csv"), strict=False):
            column.download_button(
                fmt.upper(),
                api.file_loader(f"/reports/{item['report_type']}", format=fmt),
                f"{item['report_type']}.{fmt}",
                MIME[fmt],
                key=f"dl-{index}-{n}-{fmt}",
                on_click="ignore",
                width="stretch",
            )
    for item in data.get("pending_approvals", []):
        render_approval(item, f"approval-{index}-{item['id']}", waiting)
    render_work(data, f"work-{index}")


page_header("AI Assistant", "Specialist agents answer from your organization's records.")
with api_errors():
    status = api.get("/ai/status")
    if status["mode"] == "demo":
        st.info(
            "**Demo Mode** - questions are understood by built-in rules. No language model is used and nothing leaves this computer.",
            icon=":material/science:",
        )
    elif status["ready"]:
        st.success(
            f"**LLM Mode** - {status['provider'].title()} ({status['model']}). Figures needed for an answer are sent to this provider.",
            icon=":material/smart_toy:",
        )
    else:
        st.warning(
            f"**LLM Mode without an API key** - add the {status['provider']} key to .env. Built-in rules answer until then."
        )

    state = st.session_state
    history = api.get("/ai/history", session_id=state.get("chat_id"))
    left, middle, right = st.columns([3, 1.2, 1.4], vertical_alignment="bottom")
    ids = [None, *(s["id"] for s in history["sessions"])]
    titles = {s["id"]: f"{s['title']} ({nice_date(s['updated_at'])})" for s in history["sessions"]}
    chosen = left.selectbox(
        "Conversation",
        ids,
        ids.index(state.get("chat_id")) if state.get("chat_id") in ids else 0,
        format_func=lambda i: "New conversation" if i is None else titles[i],
    )
    if chosen != state.get("chat_id"):
        state["chat_id"] = chosen
        st.rerun()
    if middle.button("New chat", icon=":material/add_comment:", width="stretch"):
        state["chat_id"] = None
        st.rerun()
    if right.button("Clear conversation", icon=":material/delete:", width="stretch", disabled=not state.get("chat_id")):

        def clear() -> None:
            api.delete(f"/ai/history/{state['chat_id']}")
            state["chat_id"] = None

        confirm("Delete this conversation?", clear, "Conversation deleted.", "Delete")

    has_approvals = any(m["payload"].get("pending_approvals") for m in history["messages"])
    waiting = {a["id"]: a for a in api.get("/ai/approvals")} if has_approvals and can("reconciliation:read") else {}
    for index, message in enumerate(history["messages"]):
        with st.chat_message(message["sender"]):
            if message["sender"] == "user":
                st.text(message["content"])
            else:
                render_answer(message, index, waiting)

    question = None
    if not history["messages"]:
        st.markdown("**Try one of these**")
        for column, chunk in zip(st.columns(2), (SUGGESTIONS[::2], SUGGESTIONS[1::2]), strict=True):
            for text in chunk:
                if column.button(text, width="stretch"):
                    question = text
    question = st.chat_input("Ask about invoices, payments, expenses or cash flow", max_chars=2000) or question
    if question:
        with st.chat_message("user"):
            st.text(question)
        with st.chat_message("assistant"), st.status("Agents are working ...", expanded=True) as progress:
            st.write("Routing the question and reading your records")
            answer = api.post("/ai/chat", {"message": question, "session_id": state.get("chat_id")})
            progress.update(label=f"Done: {', '.join(answer['agents']) or 'no agent needed'}", state="complete")
        state["chat_id"] = answer["session_id"]
        st.rerun()
