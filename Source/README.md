# Widget files

Each `.json` file here describes one CloudWatch graph. The first folder below `Source/` names the
service, which groups the report and works with `--service`. Files placed directly in `Source/`
are grouped by the namespace of their first metric.

## Placeholders

The samples use the identifiers below. A widget that still contains one is **skipped in live
runs**, so unused samples cost nothing. Replace them with your own values, or delete the files you
do not need.

| Placeholder | Replace with | Example format |
|---|---|---|
| `your-instance-id` | EC2 instance ID | `i-0123456789abcdef0` |
| `your-db-instance-id` | RDS DB instance identifier | `orders-db` |
| `your-function-name` | Lambda function name | `process-orders` |
| `your-cluster-name`, `your-service-name` | ECS cluster and service names | `main`, `web` |
| `app/your-load-balancer/1234567890abcdef` | Last part of the load balancer ARN | `app/web/50dc6c495c0c9188` |
| `targetgroup/your-target-group/1234567890abcdef` | Last part of the target group ARN | `targetgroup/web/73e2d6bc24d8a067` |
| `your-region` | AWS Region of the metric | `us-east-1` |

## What the samples need

Every sample uses metrics that AWS publishes by default, with these limits:

| File | Namespace | Metrics | Statistic | Unit | Availability |
|---|---|---|---|---|---|
| `ec2/cpu-utilization` | `AWS/EC2` | `CPUUtilization` | Average, Maximum | Percent | 5-minute data; 1-minute needs detailed monitoring (charged) |
| `ec2/network-traffic` | `AWS/EC2` | `NetworkIn`, `NetworkOut` | Sum | Bytes | As above |
| `ec2/status-checks` | `AWS/EC2` | `StatusCheckFailed_Instance`, `StatusCheckFailed_System` | Maximum | Count (0 or 1) | 1-minute data at no charge |
| `ec2/disk-operations-ebs` | `AWS/EC2` | `EBSReadOps`, `EBSWriteOps` | Sum | Count | Nitro-based instances only, not bare metal |
| `ec2/disk-operations-instance-store` | `AWS/EC2` | `DiskReadOps`, `DiskWriteOps` | Sum | Count | Instance store volumes only; otherwise 0 or no data |
| `rds/cpu-utilization` | `AWS/RDS` | `CPUUtilization` | Average, Maximum | Percent | Default |
| `rds/database-connections` | `AWS/RDS` | `DatabaseConnections` | Average, Maximum | Count | Default |
| `rds/free-storage-space` | `AWS/RDS` | `FreeStorageSpace` | Minimum | Bytes | Default |
| `rds/freeable-memory` | `AWS/RDS` | `FreeableMemory` | Average | Bytes | Default |
| `rds/read-write-latency` | `AWS/RDS` | `ReadLatency`, `WriteLatency` | Average | Seconds | Default |
| `lambda/invocations` | `AWS/Lambda` | `Invocations` | Sum | Count | Default |
| `lambda/errors` | `AWS/Lambda` | `Errors` | Sum | Count | Default |
| `lambda/duration` | `AWS/Lambda` | `Duration` | Average, p95, Maximum | Milliseconds | Default |
| `lambda/throttles` | `AWS/Lambda` | `Throttles` | Sum | Count | Default |
| `lambda/concurrent-executions` | `AWS/Lambda` | `ConcurrentExecutions` | Maximum | Count | Default |
| `ecs/cpu-utilization` | `AWS/ECS` | `CPUUtilization` | Average, Maximum | Percent | Only while tasks are running |
| `ecs/memory-utilization` | `AWS/ECS` | `MemoryUtilization` | Average, Maximum | Percent | Only while tasks are running |
| `alb/request-count` | `AWS/ApplicationELB` | `RequestCount` | Sum | Count | Default |
| `alb/target-response-time` | `AWS/ApplicationELB` | `TargetResponseTime` | Average, p95 | Seconds | Only when nonzero |
| `alb/http-5xx-errors` | `AWS/ApplicationELB` | `HTTPCode_Target_5XX_Count`, `HTTPCode_ELB_5XX_Count` | Sum | Count | The ELB metric is published only when nonzero |
| `alb/host-count` | `AWS/ApplicationELB` | `HealthyHostCount`, `UnHealthyHostCount` | Minimum, Maximum | Count | Needs both the target group and the load balancer dimension |

## Metrics that are not published by default

The samples leave these out because they need extra setup, and most add cost:

| Metric | Needs | Namespace |
|---|---|---|
| EC2 memory, swap and file system usage | CloudWatch agent on the instance | `CWAgent` by default |
| RDS per-process and operating system detail | RDS Enhanced Monitoring | Delivered to CloudWatch Logs, not as metrics |
| ECS per-task, network and storage metrics | Container Insights on the cluster | `ECS/ContainerInsights` |

You can still graph them: add a widget file with that namespace.

## File format

A file contains the JSON that the CloudWatch console shows under **Source** for a metric graph.
AWS documents it as
[metric widget structure and syntax](https://docs.aws.amazon.com/AmazonCloudWatch/latest/APIReference/CloudWatch-Metric-Widget-Structure.html).
This project adds one optional field, `"description"`. It appears in the reports and is removed
before the widget is sent to AWS.

The unit shown in reports comes from `yAxis.left.label`.
