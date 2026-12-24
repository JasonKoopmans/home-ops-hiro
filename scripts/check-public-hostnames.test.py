#!/usr/bin/env python3
"""Tests for check-public-hostnames.py. Needs PyYAML; the flux-local image has it (docs/public-exposure.md)."""
import importlib.util
import pathlib
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("checker", HERE / "check-public-hostnames.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

RENDERED = checker.RENDERED_DOMAIN


def route(name, gateway="envoy-external", hosts=None, kind="HTTPRoute", namespace="default", **spec_fields):
    body = {"parentRefs": [{"name": gateway, "namespace": "network"}], "rules": [{"backendRefs": [{"name": name}]}]}
    if hosts is not None:
        body["hostnames"] = hosts
    body.update(spec_fields)
    return {"apiVersion": "gateway.networking.k8s.io/v1", "kind": kind,
            "metadata": {"name": name, "namespace": namespace}, "spec": body}


def tunnel(*extra):
    ingress = [{"hostname": f"*.{RENDERED}", "service": checker.TUNNEL_SERVICE}, *extra, {"service": "http_status:404"}]
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "cloudflare-tunnel", "namespace": "network"},
            "data": {"config.yaml": yaml.safe_dump({"ingress": ingress})}}


def entry(host, name, **changes):
    return {"host": f"{host}.${{SECRET_DOMAIN}}", "route": f"default/{name}", "protection": "none", "why": "test", **changes}


ECHO = route("echo", hosts=[f"echo.{RENDERED}"])
ECHO_ENTRY = entry("echo", "echo")


def problems(docs, entries=(ECHO_ENTRY,)):
    return checker.check(yaml.safe_dump_all(docs), yaml.safe_dump({"hostnames": list(entries)}))[1]


class CheckTest(unittest.TestCase):
    def test_listed_hostname_passes(self):
        self.assertEqual(problems([tunnel(), ECHO]), [])

    def test_unlisted_hostname_fails(self):
        found = problems([tunnel(), ECHO, route("rss", hosts=[f"rss.{RENDERED}"])])
        self.assertEqual(len(found), 1)
        self.assertIn("rss.${SECRET_DOMAIN} (default/rss) would be public", found[0])

    def test_internal_route_is_ignored(self):
        self.assertEqual(problems([tunnel(), ECHO, route("rss", gateway="envoy-internal", hosts=["rss"])]), [])

    def test_listed_host_on_another_route_fails(self):
        self.assertTrue(problems([tunnel(), ECHO, route("other", hosts=[f"echo.{RENDERED}"])]))

    def test_second_hostname_on_a_listed_route_fails(self):
        self.assertTrue(problems([tunnel(), route("echo", hosts=[f"echo.{RENDERED}", f"new.{RENDERED}"])]))

    def test_route_without_hostnames_fails(self):
        self.assertIn("* (default/all)", problems([tunnel(), ECHO, route("all")])[0])

    def test_other_route_kinds_count(self):
        self.assertTrue(problems([tunnel(), ECHO, route("db", kind="TCPRoute")]))

    def test_gateway_in_the_routes_own_namespace(self):
        local = route("dash", hosts=[f"dash.{RENDERED}"], namespace="network", parentRefs=[{"name": "envoy-external"}])
        self.assertTrue(problems([tunnel(), ECHO, local]))

    def test_redirect_only_route_is_ignored(self):
        redirect = route("redirect", rules=[{"filters": [{"type": "RequestRedirect"}]}])
        self.assertEqual(problems([tunnel(), ECHO, redirect]), [])

    def test_knative_service_counts_unless_cluster_local(self):
        ksvc = {"apiVersion": "serving.knative.dev/v1", "kind": "Service",
                "metadata": {"name": "fn", "namespace": "default"}, "spec": {}}
        self.assertIn("fn.default.${SECRET_DOMAIN}", problems([tunnel(), ECHO, ksvc])[0])
        ksvc["metadata"]["labels"] = {"networking.knative.dev/visibility": "cluster-local"}
        self.assertEqual(problems([tunnel(), ECHO, ksvc]), [])

    def test_stale_entry_fails(self):
        self.assertIn("nothing publishes it", problems([tunnel(), ECHO], [ECHO_ENTRY, entry("old", "old")])[0])

    def test_tunnel_bypassing_the_gateway_fails(self):
        bypass = tunnel({"hostname": f"nas.{RENDERED}", "service": "http://nas:80"})
        self.assertIn("bypassing", problems([bypass, ECHO])[0])

    def test_refuses_to_pass_blind(self):
        for docs, entries in (
            ([tunnel()], [ECHO_ENTRY]),
            ([ECHO], [ECHO_ENTRY]),
            ([tunnel(), ECHO], [entry("echo", "echo", why="")]),
            ([tunnel(), ECHO], [entry("echo", "echo", protection="vibes")]),
        ):
            with self.assertRaises(checker.CannotCheck):
                problems(docs, entries)


if __name__ == "__main__":
    unittest.main()
