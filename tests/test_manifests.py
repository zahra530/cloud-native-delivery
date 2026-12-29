"""Checks on the Kubernetes manifests, the pipeline and the Argo CD apps.

Nothing here needs a cluster: the tests read the YAML and assert the properties
that are easy to lose in a review, such as a probe going missing, an image
slipping back to :latest, or a deployment losing its resource limits.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
K8S = ROOT / "k8s"


def load(path: Path):
    return yaml.safe_load(path.read_text())


def docs(path: Path):
    return [doc for doc in yaml.safe_load_all(path.read_text()) if doc]


def by_kind(path: Path, kind: str):
    return [doc for doc in docs(path) if doc.get("kind") == kind]


class BaseManifestTests(unittest.TestCase):
    def setUp(self):
        self.deployment = by_kind(K8S / "base" / "deployment.yaml", "Deployment")[0]
        self.container = self.deployment["spec"]["template"]["spec"]["containers"][0]

    def test_image_is_never_latest(self):
        image = self.container["image"]
        self.assertNotIn(":latest", image)
        self.assertTrue(image.endswith(":PLACEHOLDER"), "base must leave the tag for an overlay to set")

    def test_resource_requests_and_limits_are_set(self):
        resources = self.container["resources"]
        for section in ("requests", "limits"):
            self.assertIn("cpu", resources[section])
            self.assertIn("memory", resources[section])

    def test_limits_are_above_requests(self):
        requests, limits = self.container["resources"]["requests"], self.container["resources"]["limits"]
        self.assertLess(float(requests["memory"].rstrip("Mi")), float(limits["memory"].rstrip("Mi")))
        self.assertLess(float(requests["cpu"].rstrip("m")), float(limits["cpu"].rstrip("m")))

    def test_both_probes_use_the_right_endpoint(self):
        self.assertEqual(self.container["readinessProbe"]["httpGet"]["path"], "/readyz")
        self.assertEqual(self.container["livenessProbe"]["httpGet"]["path"], "/healthz")

    def test_container_cannot_escalate_or_write_its_root(self):
        security = self.container["securityContext"]
        self.assertFalse(security["allowPrivilegeEscalation"])
        self.assertTrue(security["readOnlyRootFilesystem"])
        self.assertEqual(security["capabilities"]["drop"], ["ALL"])

    def test_pod_runs_as_non_root(self):
        pod_security = self.deployment["spec"]["template"]["spec"]["securityContext"]
        self.assertTrue(pod_security["runAsNonRoot"])
        self.assertEqual(pod_security["runAsUser"], 1001)

    def test_rollout_cannot_drop_below_capacity(self):
        strategy = self.deployment["spec"]["strategy"]["rollingUpdate"]
        self.assertEqual(strategy["maxUnavailable"], 0)
        self.assertGreaterEqual(self.deployment["spec"]["replicas"], 2)

    def test_config_comes_from_a_configmap(self):
        sources = self.container["envFrom"]
        self.assertEqual(sources[0]["configMapRef"]["name"], "cloud-native-delivery-config")

    def test_service_selects_the_deployment(self):
        service = by_kind(K8S / "base" / "service.yaml", "Service")[0]
        labels = self.deployment["spec"]["template"]["metadata"]["labels"]
        for key, value in service["spec"]["selector"].items():
            self.assertEqual(labels[key], value)
        self.assertEqual(service["spec"]["ports"][0]["targetPort"], "http")
        named = [port for port in self.container["ports"] if port["name"] == "http"]
        self.assertTrue(named, "the service targets a named port that must exist on the container")


class OverlayTests(unittest.TestCase):
    def test_staging_sets_a_tag_and_one_replica(self):
        overlay = load(K8S / "overlays" / "staging" / "kustomization.yaml")
        self.assertEqual(overlay["namespace"], "staging")
        self.assertEqual(overlay["images"][0]["newTag"], "staging-latest")
        self.assertEqual(overlay["replicas"][0]["count"], 1)

    def test_production_sets_a_version_tag_and_three_replicas(self):
        overlay = load(K8S / "overlays" / "production" / "kustomization.yaml")
        self.assertEqual(overlay["namespace"], "production")
        self.assertNotEqual(overlay["images"][0]["newTag"], "latest")
        self.assertEqual(overlay["replicas"][0]["count"], 3)

    def test_both_overlays_build_on_the_same_base(self):
        for name in ("staging", "production"):
            overlay = load(K8S / "overlays" / name / "kustomization.yaml")
            self.assertEqual(overlay["resources"], ["../../base"])

    def test_production_has_an_autoscaler_that_starts_at_its_replica_count(self):
        hpa = by_kind(K8S / "overlays" / "production" / "hpa.yaml", "HorizontalPodAutoscaler")[0]
        overlay = load(K8S / "overlays" / "production" / "kustomization.yaml")
        self.assertEqual(hpa["spec"]["minReplicas"], overlay["replicas"][0]["count"])
        self.assertGreater(hpa["spec"]["maxReplicas"], hpa["spec"]["minReplicas"])
        self.assertEqual(hpa["spec"]["scaleTargetRef"]["name"], "cloud-native-delivery")

    def test_each_overlay_sets_its_own_environment(self):
        for name, expected in (("staging", "staging"), ("production", "production")):
            patch = load(K8S / "overlays" / name / "config-patch.yaml")
            self.assertEqual(patch["data"]["ENVIRONMENT"], expected)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.ci = load(ROOT / ".gitlab-ci.yml")

    def test_stages_run_in_a_sensible_order(self):
        self.assertEqual(self.ci["stages"], ["test", "build", "scan", "deploy", "promote"])

    def test_every_job_names_a_known_stage(self):
        for name, job in self.ci.items():
            if name in ("stages", "variables", "default"):
                continue
            self.assertIn(job["stage"], self.ci["stages"], f"{name} has an unknown stage")

    def test_build_and_deploy_only_run_on_the_default_branch(self):
        for job in ("build-image", "deploy-staging"):
            rule = self.ci[job]["rules"][0]
            self.assertEqual(rule["if"], "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH")

    def test_production_is_manual(self):
        self.assertEqual(self.ci["promote-production"]["rules"][0]["when"], "manual")

    def test_the_image_is_scanned_before_it_is_deployed(self):
        order = self.ci["stages"]
        self.assertLess(order.index("scan"), order.index("deploy"))

    def test_deploys_change_git_not_the_cluster(self):
        for job in ("deploy-staging", "promote-production"):
            script = " ".join(self.ci[job]["script"])
            self.assertIn("git commit", script)
            self.assertNotIn("kubectl apply", script)

    def test_the_deploy_jobs_edit_the_right_overlay(self):
        staging = " ".join(self.ci["deploy-staging"]["script"])
        production = " ".join(self.ci["promote-production"]["script"])
        self.assertIn("cd k8s/overlays/staging", staging)
        self.assertIn("cd k8s/overlays/production", production)


class GitOpsTests(unittest.TestCase):
    def test_staging_syncs_itself_and_production_does_not(self):
        staging = load(ROOT / "argocd" / "staging.yaml")["spec"]
        production = load(ROOT / "argocd" / "production.yaml")["spec"]
        self.assertTrue(staging["syncPolicy"]["automated"]["selfHeal"])
        self.assertTrue(staging["syncPolicy"]["automated"]["prune"])
        self.assertNotIn("automated", production.get("syncPolicy", {}))

    def test_each_application_points_at_its_own_overlay_and_namespace(self):
        for name, namespace in (("staging", "staging"), ("production", "production")):
            spec = load(ROOT / "argocd" / f"{name}.yaml")["spec"]
            self.assertEqual(spec["source"]["path"], f"k8s/overlays/{name}")
            self.assertEqual(spec["destination"]["namespace"], namespace)

    def test_both_applications_track_the_same_repository(self):
        urls = {load(ROOT / "argocd" / f"{name}.yaml")["spec"]["source"]["repoURL"]
                for name in ("staging", "production")}
        self.assertEqual(len(urls), 1)


class ContainerTests(unittest.TestCase):
    def setUp(self):
        self.dockerfile = (ROOT / "app" / "Dockerfile").read_text()

    def test_image_runs_as_a_non_root_user(self):
        self.assertIn("USER 1001", self.dockerfile)

    def test_base_image_is_pinned_to_a_version_not_a_floating_tag(self):
        self.assertIn("FROM python:3.12-slim", self.dockerfile)
        self.assertNotIn(":latest", self.dockerfile)

    def test_build_tools_do_not_reach_the_runtime_image(self):
        self.assertIn("AS build", self.dockerfile)
        self.assertIn("COPY --from=build", self.dockerfile)

    def test_container_has_a_healthcheck(self):
        self.assertIn("HEALTHCHECK", self.dockerfile)


if __name__ == "__main__":
    unittest.main()
