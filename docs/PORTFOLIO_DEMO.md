# Portfolio demonstration

**Developed by Craig Brunton with AI-assisted coding.**

This project demonstrates a controlled approach to a familiar support task: reviewing and changing shared-mailbox permissions. It is a local prototype with a synthetic demonstration, not a claim of production deployment or completed live Exchange validation.

## Watch the recorded demo

Open [the offline HTML recording](demo/index.html) from a downloaded checkout in a browser. It has Play/Pause, Restart and a full transcript. GitHub's source view does not execute the HTML. The accompanying [asciinema recording](demo/portfolio.cast) is generated from actual stdout of the Python demo:

```sh
asciinema play docs/demo/portfolio.cast
```

No player dependencies or network access are required for the HTML recording. It contains only fictional tenant data. Approval is visibly simulated. Jira publication is not simulated as a successful live integration in the recording.

## Run and reproduce

```sh
uv run python scripts/portfolio_demo.py
uv run python scripts/record_demo.py
```

The second command records a fresh demonstration and recreates both assets. Both commands create temporary synthetic state and ignore live tenant configuration.

## What to explain in an interview

- Why Full Access and Send As are modelled separately.
- How the plan captures the intended action and identity snapshot.
- Why terminal approval is useful but not an independent security boundary.
- How stale plans, duplicate application and uncertain remote outcomes are handled.
- Why direct-access reporting cannot prove effective access or full offboarding.
- Why the PowerShell process accepts structured JSON rather than arbitrary commands.
- How Jira links evidence to a change without treating ticket text as authorisation.
- Which parts have automated mock coverage and which require a real lab.

See [architecture](ARCHITECTURE.md) and [validation](TEST_REPORT.md) for technical detail and limits.
