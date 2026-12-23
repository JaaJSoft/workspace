"""The example Kubernetes manifests name each other's objects.

`kubectl apply` accepts an Ingress whose Service does not exist: the site then
answers 503 and nothing says which name is wrong.
"""

import unittest

import yaml
from django.conf import settings

MANIFESTS = settings.BASE_DIR / "docs" / "deployments" / "kubernetes"


def _objects(kind):
    return [
        document
        for path in sorted(MANIFESTS.glob("*.yaml"))
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8"))
        if document and document["kind"] == kind
    ]


class KubernetesManifestsTests(unittest.TestCase):
    def test_every_ingress_backend_is_a_service_of_the_manifests(self):
        exposed = {
            (service["metadata"]["name"], port["port"])
            for service in _objects("Service")
            for port in service["spec"]["ports"]
        }
        backends = {
            (backend["name"], backend["port"]["number"])
            for ingress in _objects("Ingress")
            for rule in ingress["spec"]["rules"]
            for backend in (
                path["backend"]["service"] for path in rule["http"]["paths"]
            )
        }
        self.assertTrue(backends)
        self.assertEqual(backends - exposed, set())
