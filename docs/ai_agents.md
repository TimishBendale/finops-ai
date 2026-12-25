# AI agents

## Workflow

The graph is defined in [backend/app/agents/graph.py](../backend/app/agents/graph.py).

| Node | Job |
|---|---|
| `validate_request` | Rejects empty questions and users without AI access |
| `classify_intent` | Decides which specialists are needed |
| `supervisor` | Runs them in turn and limits the number of steps |
| specialist agents | Choose tools and turn results into findings, tables and charts |
| `tool_execution` | Validates arguments, runs tools and records errors |
| `human_approval` | Saves proposed changes as an approval request |
| `response_generation` | Combines the findings and checks amounts |
| `error_handler` | Produces a safe message when something fails |

| Specialist | Answers questions about |
|---|---|
| `reporting_agent` | Totals, comparisons, single invoices, reports, financial health |
| `overdue_agent` | Overdue invoices, top debtors, collection priorities, payment behaviour, reminder drafts |
| `cash_flow_agent` | Net cash flow, forecasts and what-if scenarios |
| `anomaly_agent` | Duplicates, unusual amounts, inconsistent records |
| `reconciliation_agent` | Bank matching proposals |

## Example

For "Show overdue invoices, identify the three customers who owe the most, and draft payment reminders":

1. The classifier selects the overdue agent and extracts the limit of three.
2. The agent calls `get_overdue_invoices`, `get_customer_balance` and `generate_payment_reminder`.
3. The answer combines a summary, a chart, two tables and three drafts. Nothing is sent.

Below each reply, "Sources and calculations" names the records and the method used, and "Agent activity" lists
each agent, tool, record count, status and duration. Prompts, passwords and keys are never part of it.

## Demo mode and LLM mode

| | Demo mode | LLM mode |
|---|---|---|
| Understanding a question | Regular-expression rules | Language model |
| Choosing tools | Rules | Model tool calling, limited to the agent's own tools |
| Calculations | Python and SQL | Python and SQL |
| Wording | Templates | Language model |
| Data leaves the computer | No | Results needed for the answer |

Both modes use the same graph, tools and permissions. If the provider fails or the key is missing, the
rules take over and the answer says so.

## Safeguards

- **No SQL from the model.** It can call 22 typed tools. Unknown arguments are rejected.
- **Same permissions.** Tools run as the signed-in user, inside that user's organization.
- **Untrusted text is marked.** Descriptions and names from records are wrapped as data, so an
  instruction hidden in an invoice note is not treated as a command. This lowers the risk but is not a
  guarantee, which is why agents have no tool that changes invoices or payments.
- **Amounts are checked.** Monetary amounts in a model's answer must appear in the tool results.
  Otherwise the answer is replaced by the calculated one.
- **Less personal data.** Contact details are removed before results are sent to a provider.

## Human approval

A reconciliation proposal is stored in `pending_approvals` and expires after seven days. An
administrator decides on it in the chat, in the Approval Center or through
`POST /api/v1/ai/approvals/{id}/decision`. The permission, status and balances are checked again at that
point. Storing the request in the database, rather than pausing the graph in memory, means it survives a
restart.
