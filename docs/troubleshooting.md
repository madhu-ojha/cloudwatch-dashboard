# Troubleshooting

Start with these. Neither calls AWS:

```bash
python main.py --validate
python main.py --dry-run
```

| Message or symptom | Cause and solution |
|---|---|
| `nothing to export: all ... widgets were skipped` | Every widget still has a placeholder or belongs to another Region. Edit the files in `Source/`, or try `--demo`. |
| `AWS credentials are not usable: Unable to locate credentials` | Run `aws sts get-caller-identity`. Sign in, or choose a profile with `--profile`. |
| `The config profile (...) could not be found` | List the available names with `aws configure list-profiles`. |
| `ExpiredToken`, or an SSO token error | Sign in again, for example with `aws sso login --profile NAME`. |
| `InvalidClientTokenId` or `UnrecognizedClientException` in one Region | The Region is probably not enabled for your account. |
| `no AWS Region is set` | Use `--region`, `aws.regions` or `AWS_DEFAULT_REGION`. |
| `AccessDenied` for `GetMetricWidgetImage` | Add the permissions in [iam/local-policy.json](iam/local-policy.json). |
| `statistics are unavailable: AccessDenied` | `cloudwatch:GetMetricData` is missing. Add it, or use `--no-statistics`. |
| `Throttling` after several attempts | Another tool may be using the same quota of 20 images per second and Region. Raise `aws.max_attempts` or run at another time. |
| `ValidationError` for one widget | CloudWatch refused the JSON. Compare it with the **Source** tab of the graph in the console. |
| `unknown setting` | A name in the YAML file is misspelled or in the wrong section. Compare it with `config/config.example.yaml`. |
| `S3 upload ... AccessDenied` | Check the bucket name, the prefix in the policy and, with a KMS key, the key's permissions. |
| `MessageRejected` or `Email address is not verified` | The sender, or in the sandbox a recipient, is not verified in the SES Region in use. |
| `period raised from ...` | Not an error. CloudWatch no longer keeps data at the finer resolution for the start of that range. |

## A graph is empty or a metric shows "No data"

"No data" means that CloudWatch returned no datapoints. Check in this order:

1. **Region:** the resource must be in the Region shown next to the graph.
2. **Identifiers:** dimension values must match exactly. For load balancers and target groups use the
   last part of the ARN, such as `app/web/50dc6c495c0c9188`.
3. **Event-driven metrics:** `HTTPCode_ELB_5XX_Count` and similar metrics exist only when something
   happened. ECS metrics exist only while tasks are running.
4. **Instance type:** `EBSReadOps` needs a Nitro-based instance, and `DiskReadOps` needs instance store
   volumes.
5. **Period:** basic monitoring publishes EC2 metrics every 5 minutes, so a 60-second period shows gaps.

An orange triangle in a graph comes from CloudWatch: it could not load all requested datapoints. Use a
longer period or a shorter time range.

## Lambda

| Symptom | Solution |
|---|---|
| `Unable to import module` | The package was built for another Python version or architecture. Use the same values in the build script and `terraform.tfvars`. |
| Widgets fail with `not attempted: the execution time limit was close` | Raise `lambda_timeout_seconds`, or split the work with the `services` event field. |
| `Runtime.OutOfMemory`, or `signal: killed` | Raise `lambda_memory_mb`. |
| A change to a widget has no effect | Run `python scripts/build_lambda.py` and `terraform apply` again. |
| The result is `"status": "duplicate"` | This run was already delivered. Start a manual run without `scheduled_time`, or delete its `_complete` object. |
| No report and no log | Check that the schedule is enabled, then look at the failure queue. |

## Windows

- If PowerShell refuses to activate the environment, run
  `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned` and try again.
- Use `py` if `python` opens the Microsoft Store.
