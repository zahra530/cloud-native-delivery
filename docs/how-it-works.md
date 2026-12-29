# How the delivery works

## GitOps, in one paragraph

The cluster does not get instructions from a pipeline. It gets them from a repository. Argo CD runs inside the cluster, watches the repository, and reconciles what is deployed against what the files say. A deploy is therefore a commit, a rollback is a revert, and the state of production is something you can read rather than something you have to ask a cluster about.

## Why the pipeline commits instead of applying

A pipeline with cluster credentials can do anything, at any time, and leave nothing behind that says what it did. The commit-based version has three properties that matter:

- **Audit.** The deployment history is the git history, with an author and a diff for every change.
- **Recovery.** Reverting a bad release is `git revert`, and it works even if the pipeline is broken.
- **Drift detection.** Argo CD compares the cluster to the repository continuously. If somebody edits a deployment by hand, it shows as out of sync, and with `selfHeal` it is put back.

The cost is latency: a deploy takes as long as a commit plus a sync rather than the length of one job. That is a good trade for anything running in production.

## Kustomize rather than a template

The base describes the workload once. The overlays describe the differences:

| Field | Base | Staging | Production |
| --- | --- | --- | --- |
| replicas | 2 | 1 | 3 |
| image tag | PLACEHOLDER | staging tag | release tag |
| namespace | none | staging | production |
| HPA | none | none | 3 to 10 |

A template language would let each environment drift into its own shape. Kustomize makes the differences visible and small: if production needs something staging does not, it appears as a patch in the overlay, and a reviewer can see it.

The base image tag is deliberately `PLACEHOLDER`. It is not a valid tag, so a manifest built without an overlay fails loudly instead of deploying whatever `latest` happens to be.

## Probes, and why there are two

Kubernetes asks two different questions and the answers have different consequences.

**Readiness:** should this pod receive traffic? A failing readiness probe removes the pod from the service endpoints. Nothing restarts.

**Liveness:** is this process broken beyond recovery? A failing liveness probe kills the container and starts a new one.

Checking a database in a liveness probe is the classic mistake: the database goes slow, every pod fails liveness, every pod restarts, and now nothing is warm and the database is under more load than before. Here liveness checks only that the process answers, and readiness checks that it is ready to serve.

## Security context, line by line

```yaml
runAsNonRoot: true          # a container escape lands as root otherwise
runAsUser: 1001             # matches the user created in the Dockerfile
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true # nothing the process does can persist
capabilities:
  drop: ["ALL"]             # no raw sockets, no chown, no ptrace
```

None of these cost anything for a service that only reads config and writes responses, and together they remove most of what an attacker would want after a foothold.

## Resource requests and limits

Requests are what the scheduler reserves: 50m CPU and 64Mi of memory, which is enough for two gunicorn workers serving JSON. Limits are the ceiling: 250m and 192Mi. A pod that exceeds its memory limit is killed, which is better than a node running out of memory and taking unrelated pods with it.

The HPA scales on CPU utilisation against the request, so the request has to be realistic. Set it too low and the autoscaler sees 200% utilisation at idle and scales for no reason.

## The Dockerfile

Multi-stage, because build tooling does not belong in a runtime image. The first stage creates a virtualenv with the dependencies; the second copies that virtualenv into a clean `python:3.12-slim` and copies the application code as a non-root user. The result carries no compiler, no pip cache and no source for anything it does not need.

`PYTHONDONTWRITEBYTECODE` and `PYTHONUNBUFFERED` are there for the container case: no `.pyc` files written to a read-only filesystem, and logs that appear immediately rather than sitting in a buffer until the process exits.
