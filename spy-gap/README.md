# SPY Gap Watch

Checks SPY every 10 minutes from 9:30 to 4:00 ET on weekdays and records whether an opening gap has
filled (gap up or down → yesterday's close) or a gap down has reached yesterday's high. Includes a
small rule engine: JSON rules (allowlisted fields and operators, no eval) that are recorded once per
day when they match, plus a history check over daily bars.

Pages: ivarsolutions.net/spy/ (Gap Watch) and ivarsolutions.net/spy/rules/ (rule editor).

| Path | What it is |
|---|---|
| `src/lambda_function.py` | Scheduled check + read-only API (Lambda Function URL) |
| `src/rules.py` | Rule validation and evaluation |
| `template.yaml` | AWS SAM: Lambda, Function URL, DynamoDB table (7-day TTL), EventBridge Scheduler |
| `web/` | The two pages, uploaded to the site bucket by `deploy-web.sh` |
| `tests/test_app.py` | Tests: `python -m pytest tests` (needs boto3, moto and pytest) |

## Deploy

```bash
./deploy.sh <deploy-bucket> spy-gap AppPassword=...   # first time; later deploys keep the password
./deploy-web.sh                                        # upload the pages and refresh CloudFront
```

`AppPassword` protects adding, changing and deleting rules. It is a stack parameter, never stored in this repo.
