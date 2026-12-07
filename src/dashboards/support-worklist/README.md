# Support Worklist

A sample of dashboard actions (decision 0026). The support team works through chats whose guest ended unhappy: take
one, follow it up, and mark it resolved or no action needed, with a note. Status, owner and notes are saved in
Lakebase; Unity Catalog is only read.

## Data

`samples.wanderbricks.customer_support_logs` (1,900 chats, October 2022 to July 2025). A chat is in the worklist when
the guest's last message has a negative tone (1,554 chats). Topics and tones are grouped the same way as Guest
Experience (`../guest-experience/sql/tickets.sql`). Names and contact details are never read; the page shows the
first 280 characters of the guest's first message.

| Dataset | SQL | Rows | Parameters |
|---|---|---|---|
| `unhappy` | `sql/unhappy.sql` | 1,554 | none |

## Actions

| Button | Status | Owner | Note |
|---|---|---|---|
| Take it | in progress | the person who pressed it | optional |
| Resolved | resolved | unchanged | required |
| No action needed | no action | unchanged | required |
| Reopen | new | cleared | optional |
| Add note | unchanged | unchanged | required |

Only members of `lakedash-users` may press buttons (`actions: groups`); anyone else who can open the dashboard sees
the statuses, owners and notes read-only. That is the portal's default viewer group, so it mostly keeps out admins
who aren't in it. A real worklist should name the team that works it. Without a Lakebase connection
(docs/OPERATIONS.md, "Dashboard actions") the page still loads and says actions aren't set up.
