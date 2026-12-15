# Security policy

## Reporting a vulnerability

Please don't open a public issue or pull request for a security problem.

Use **Report a vulnerability** on this repository's **Security** tab (GitHub private vulnerability reporting). The
report goes to the maintainer privately, and the fix can be prepared there before anything is public.

A useful report says:
- what you found and what it lets someone do,
- the steps to reproduce it, on sample data where possible,
- the release tag or commit you tested,
- anything that limits it (a group membership, a setting, a specific dashboard).

Never include real credentials, tokens, workspace hosts or people's data in a report.

## What to expect

LakeDash is maintained by a small team. These are targets, not a contract:

| Step | Target |
|---|---|
| We confirm we received the report | 5 business days |
| We tell you whether we can reproduce it and how serious we think it is | 10 business days |
| A fix or a documented workaround for a confirmed high-severity problem | 30 days |

We will keep you informed, agree a disclosure date with you, and credit you in the changelog if you want that.

## Supported versions

Fixes go into `main` and the next tagged release. Older tags are not patched: update to the latest release.

## What counts

In scope: the app (`src/`), the scripts, the deploy pipelines and the sample dashboards. Examples of what we want
to hear about:
- reading data a viewer's Unity Catalog grants don't allow,
- one viewer being served another viewer's cached result,
- a dashboard page loading from or sending to another site despite the Content-Security-Policy,
- a way past the SQL rules (read-only, allowed catalogs) or the page and shared-SQL review gate,
- a dashboard action written by someone who may not press that button,
- a token or credential appearing in a log, a page or a response.

Out of scope:
- dashboards, SQL or settings you added in your own copy,
- how your workspace, groups or grants are set up,
- problems in Databricks itself (report those to Databricks),
- vulnerabilities in a dependency with no way to reach them through LakeDash, though we still want to know.

## How the project limits risk

- The security model is described in [docs/DESIGN.md](docs/DESIGN.md#security-model).
- Dependencies are locked to exact versions with hashes (`src/requirements.txt`) and checked every week against
  published vulnerabilities (`.github/workflows/audit.yml`). See
  [docs/decisions/0027-locked-dependencies-and-security-policy.md](docs/decisions/0027-locked-dependencies-and-security-policy.md).
- Releases are git tags on `main`; the changes in each are listed in [CHANGELOG.md](CHANGELOG.md).
