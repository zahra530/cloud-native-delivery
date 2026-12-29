# Cloud-native delivery

A small service and the pipeline that ships it: containerised, deployed to Kubernetes through Kustomize overlays, built and scanned by GitLab CI, and synced by Argo CD so that git is the only thing that changes the cluster.

Built around the cloud computing coursework stack: Docker, Kubernetes, GitLab CI and Argo CD.

## What is here

```
app/          the service, its Dockerfile and dependencies
k8s/base/     deployment, service, configmap, kustomization
k8s/overlays/ staging and production: replicas, tags, namespace, HPA
argocd/       one Application per environment
.gitlab-ci.yml  test, build, scan, deploy, promote
tests/        28 checks over the manifests, the pipeline and the Argo CD apps
```

## The delivery flow

1. **Test.** Lint the app and run the manifest tests. The tests read the YAML and assert the things a reviewer would otherwise have to remember: no `:latest`, probes on the right endpoints, resource limits above requests, a non-root user, capabilities dropped, the service selecting the deployment's labels.
2. **Build.** A multi-stage Dockerfile: dependencies are installed into a virtualenv in a build stage, and the runtime image copies only that. No compiler, no pip cache, no build tools in what ships.
3. **Scan.** Trivy fails the pipeline on high or critical vulnerabilities that have a fix available.
4. **Deploy.** The staging job does not run `kubectl apply`. It rewrites the image tag in the staging overlay and commits it. Argo CD sees the commit and syncs.
5. **Promote.** Production is the same job with a manual gate, so a release is a decision rather than a side effect of merging.

That last choice is the point of the whole repo. When the cluster is only ever changed by a commit, the git history is the deployment history: you can see what is running, who changed it, and roll back by reverting.

## Environments

| | staging | production |
| --- | --- | --- |
| Namespace | staging | production |
| Replicas | 1 | 3, autoscaling to 10 at 70% CPU |
| Image tag | commit SHA | release tag, changed only by the promote job |
| Argo CD sync | automatic, with prune and self-heal | manual |
| Config | `ENVIRONMENT=staging` | `ENVIRONMENT=production` |

Both overlays build on the same base, so the deployment, probes, security context and resource limits are written once. An overlay only says what is different.

## Running it

The manifests are checked without a cluster:

```bash
pip install pyyaml
python3 -m unittest discover -s tests -v
```

To put it on a cluster, build and push the image, point `argocd/staging.yaml` at your repository, and apply it:

```bash
docker build -t registry.gitlab.com/<group>/cloud-native-delivery:dev app
kubectl apply -f argocd/staging.yaml
kustomize build k8s/overlays/production   # what Argo CD would apply
```

## Why the details matter

**Probes.** Readiness on `/readyz` and liveness on `/healthz` are separate on purpose. A liveness probe that checks a dependency restarts healthy pods when the database is slow, which turns a small problem into an outage.

**`maxUnavailable: 0`.** With two replicas and a rolling update that cannot take one out of service before another is ready, a deploy never drops below full capacity. It is slower, and it is the difference between a rollout and a gap in service.

**A read-only root filesystem with all capabilities dropped.** The container writes nothing to disk, so nothing it does can persist. If it is compromised, the attacker has no writable filesystem and no capabilities to work with.

**Config from a ConfigMap, per overlay.** The same image runs in both environments; only the config differs. That is what makes a staging deploy evidence for a production one.

## What this is not

There is no Terraform here: the cluster is assumed to exist. There is no secret management: `envFrom` reads a ConfigMap because nothing in this service is sensitive, and a real one would use Sealed Secrets or an external secret store. And there is no service mesh or policy engine; those are the next layer, not the first.
