"""User management (administrators)."""

import streamlit as st

from frontend.components.ui import api_errors, badge, confirm, data_table, dialog, page_header, run_action
from frontend.services import api_client as api

ROLES = ["VIEWER", "ACCOUNTANT", "ADMIN"]


@dialog("Add user")
def user_form() -> None:
    """Create a user with any role."""
    with st.form("user", border=False):
        body = {
            "full_name": st.text_input("Full name"),
            "email": st.text_input("Email"),
            "password": st.text_input(
                "Initial password",
                type="password",
                help="At least 10 characters with upper case, lower case and a digit.",
            ),
            "role": st.selectbox("Role", ROLES),
        }
        if st.form_submit_button("Add user", type="primary"):
            run_action(lambda: api.post("/users", body), "User added.")


page_header("User Management", "Control who can see and change financial records.")
if st.button("Add user", type="primary", icon=":material/person_add:"):
    user_form()
with api_errors():
    users = api.get("/users")
    rows = [{**u, "state": "Active" if u["is_active"] else "Inactive"} for u in users]
    picked = data_table(
        rows,
        {"full_name": "Name", "email": "Email", "role": "Role", "state": "Status", "last_login_at": "Last sign-in"},
        dates=["last_login_at"],
        status="state",
        selectable=True,
        key="users_table",
    )
    if not picked:
        st.info("Select a user to change the role or access.", icon=":material/touch_app:")
    else:
        user = rows[picked[0]]
        st.subheader(user["full_name"], anchor=False)
        st.markdown(badge(user["state"]), unsafe_allow_html=True)
        path = f"/users/{user['id']}"
        a, b, c = st.columns([1.5, 1, 1.2], vertical_alignment="bottom")
        role = a.selectbox("Role", ROLES, ROLES.index(user["role"]), key=f"role-{user['id']}")
        if b.button("Save role", disabled=role == user["role"], width="stretch"):
            confirm(f"Change {user['full_name']} to {role}?", lambda: api.put(path, {"role": role}), "Role updated.")
        if user["is_active"]:
            if c.button("Deactivate", width="stretch"):
                confirm(
                    f"Deactivate {user['full_name']}? All of their sessions end immediately.",
                    lambda: api.put(path, {"is_active": False}),
                    "User deactivated.",
                    "Deactivate",
                )
        elif c.button("Activate", width="stretch"):
            run_action(lambda: api.put(path, {"is_active": True}), "User activated.")
