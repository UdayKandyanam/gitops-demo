import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHARTS = {
    "platform-api": ROOT / "charts/platform-api",
    "checkout-api": ROOT / "charts/checkout-api",
}
REPO_URL = "https://github.com/UdayKandyanam/gitops-demo.git"


def load(relative):
    return yaml.safe_load((ROOT / relative).read_text())


def applications():
    return [yaml.safe_load(p.read_text()) for p in sorted((ROOT / "apps").glob("*.yaml"))]


def merged_values(env_file, chart="platform-api"):
    values = load(f"charts/{chart}/values.yaml")
    override = load(f"charts/{chart}/{env_file}")

    def merge(base, extra):
        for key, value in extra.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                merge(base[key], value)
            else:
                base[key] = value
        return base

    return merge(values, override)


def base_values(chart):
    return load(f"charts/{chart}/values.yaml")


def render(template, values, chart="platform-api", release="platform-api"):
    """Substitute the plain value references these templates use.

    This is not Helm. It covers the references in this chart so the
    rendered YAML can be parsed and checked. Anything left over after
    substitution fails the test instead of passing silently.
    """
    text = (CHARTS[chart] / "templates" / template).read_text()
    text = text.replace("{{ .Release.Name }}", release)

    def lookup(match):
        node = values
        for part in match.group(1).split("."):
            node = node[part]
        return str(node)

    text = re.sub(r"\{\{ \.Values\.([\w.]+) \}\}", lookup, text)
    assert "{{" not in text, f"unrendered template syntax left in {template}"
    return yaml.safe_load(text)


def test_root_app_points_at_the_apps_directory():
    root = load("argocd/root-app.yaml")
    assert root["kind"] == "Application"
    assert root["metadata"]["namespace"] == "argocd"
    assert root["spec"]["source"]["repoURL"] == REPO_URL
    assert root["spec"]["source"]["path"] == "apps"
    assert (ROOT / "apps").is_dir()


def test_every_app_file_is_an_application_in_the_platform_project():
    apps = applications()
    assert {a["metadata"]["name"] for a in apps} == {
        "platform-api",
        "platform-api-staging",
        "checkout-api",
    }
    for app in apps:
        assert app["apiVersion"] == "argoproj.io/v1alpha1"
        assert app["kind"] == "Application"
        assert app["metadata"]["namespace"] == "argocd"
        assert app["spec"]["project"] == "platform"
        assert "resources-finalizer.argocd.argoproj.io" in app["metadata"]["finalizers"]


def test_apps_point_at_the_chart_and_existing_value_files():
    for app in applications():
        source = app["spec"]["source"]
        assert source["repoURL"] == REPO_URL
        assert source["targetRevision"] == "main"
        chart_dir = ROOT / source["path"]
        assert (chart_dir / "Chart.yaml").is_file()
        for value_file in source.get("helm", {}).get("valueFiles", []):
            assert (chart_dir / value_file).is_file(), value_file


def test_app_destinations_are_allowed_by_the_project():
    project = load("argocd/project.yaml")
    assert project["kind"] == "AppProject"
    assert project["spec"]["sourceRepos"] == [REPO_URL]
    allowed = {d["namespace"] for d in project["spec"]["destinations"]}
    for app in applications() + [load("argocd/root-app.yaml")]:
        assert app["spec"]["destination"]["namespace"] in allowed


def test_sync_is_automated_with_prune_and_self_heal():
    for app in applications() + [load("argocd/root-app.yaml")]:
        automated = app["spec"]["syncPolicy"]["automated"]
        assert automated == {"prune": True, "selfHeal": True}
    for app in applications():
        assert "CreateNamespace=true" in app["spec"]["syncPolicy"]["syncOptions"]


def test_project_only_allows_namespace_as_a_cluster_resource():
    project = load("argocd/project.yaml")
    assert project["spec"]["clusterResourceWhitelist"] == [{"group": "", "kind": "Namespace"}]


def test_chart_metadata_is_well_formed():
    for chart_name in ("platform-api", "checkout-api"):
        chart = load(f"charts/{chart_name}/Chart.yaml")
        assert chart["apiVersion"] == "v2"
        assert chart["name"] == chart_name
        assert re.fullmatch(r"\d+\.\d+\.\d+", chart["version"])
        assert re.fullmatch(r"\d+\.\d+\.\d+", chart["appVersion"])


def test_image_tag_is_pinned_in_every_environment():
    for env in ("values-staging.yaml", "values-prod.yaml"):
        values = merged_values(env)
        assert values["image"]["repository"]
        assert values["image"]["tag"] not in ("", "latest")
    checkout = base_values("checkout-api")
    assert checkout["image"]["repository"]
    assert checkout["image"]["tag"] not in ("", "latest")


def test_prod_runs_more_replicas_and_bigger_resources_than_staging():
    staging = merged_values("values-staging.yaml")
    prod = merged_values("values-prod.yaml")
    assert prod["replicaCount"] > staging["replicaCount"]
    assert prod["resources"]["requests"]["memory"] != staging["resources"]["requests"]["memory"]


def test_rendered_deployment_selectors_match_pod_labels():
    deployment = render("deployment.yaml", merged_values("values-prod.yaml"))
    assert deployment["kind"] == "Deployment"
    assert deployment["spec"]["replicas"] == 2
    selector = deployment["spec"]["selector"]["matchLabels"]
    pod_labels = deployment["spec"]["template"]["metadata"]["labels"]
    assert selector == pod_labels


def test_rendered_container_probes_health_and_reads_keys_from_the_secret():
    deployment = render("deployment.yaml", merged_values("values-prod.yaml"))
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert container["image"].endswith(":0.1.0")
    for probe in ("readinessProbe", "livenessProbe"):
        assert container[probe]["httpGet"] == {"path": "/health", "port": "http"}
    args = container["args"]
    keys_path = args[args.index("--keys") + 1]
    mount = container["volumeMounts"][0]
    assert keys_path.startswith(mount["mountPath"] + "/")
    assert mount["readOnly"] is True
    volume = deployment["spec"]["template"]["spec"]["volumes"][0]
    assert volume["secret"]["secretName"] == "platform-api-keys"


def test_rendered_pod_runs_non_root_with_a_read_only_filesystem():
    deployment = render("deployment.yaml", merged_values("values-prod.yaml"))
    pod_spec = deployment["spec"]["template"]["spec"]
    assert pod_spec["automountServiceAccountToken"] is False
    assert pod_spec["securityContext"]["runAsNonRoot"] is True
    container = pod_spec["containers"][0]
    security = container["securityContext"]
    assert security["allowPrivilegeEscalation"] is False
    assert security["readOnlyRootFilesystem"] is True
    assert security["capabilities"]["drop"] == ["ALL"]
    assert container["resources"]["requests"]["cpu"] == "250m"


def test_rendered_service_routes_to_the_container_port():
    values = merged_values("values-prod.yaml")
    service = render("service.yaml", values)
    deployment = render("deployment.yaml", values)
    assert service["spec"]["selector"] == deployment["spec"]["selector"]["matchLabels"]
    port = service["spec"]["ports"][0]
    container_port = deployment["spec"]["template"]["spec"]["containers"][0]["ports"][0]
    assert port["targetPort"] == container_port["name"] == "http"
    assert container_port["containerPort"] == 8080


def test_rendered_service_account_matches_the_deployment():
    values = merged_values("values-prod.yaml")
    account = render("serviceaccount.yaml", values)
    deployment = render("deployment.yaml", values)
    assert account["kind"] == "ServiceAccount"
    assert account["automountServiceAccountToken"] is False
    assert deployment["spec"]["template"]["spec"]["serviceAccountName"] == account["metadata"]["name"]


def test_rendered_network_policy_limits_ingress_to_the_api_port():
    values = merged_values("values-prod.yaml")
    policy = render("networkpolicy.yaml", values)
    deployment = render("deployment.yaml", values)
    assert policy["kind"] == "NetworkPolicy"
    assert policy["spec"]["podSelector"]["matchLabels"] == deployment["spec"]["selector"]["matchLabels"]
    assert set(policy["spec"]["policyTypes"]) == {"Ingress", "Egress"}
    ingress = policy["spec"]["ingress"]
    assert len(ingress) == 1
    assert ingress[0]["from"] == [{"podSelector": {}}]
    assert ingress[0]["ports"] == [{"protocol": "TCP", "port": 8080}]


def test_rendered_network_policy_allows_dns_egress_only():
    values = merged_values("values-prod.yaml")
    policy = render("networkpolicy.yaml", values)
    egress = policy["spec"]["egress"]
    assert len(egress) == 1
    ports = egress[0]["ports"]
    assert {(p["protocol"], p["port"]) for p in ports} == {("UDP", 53), ("TCP", 53)}


def test_checkout_api_app_installs_its_chart_in_its_own_namespace():
    apps = {a["metadata"]["name"]: a for a in applications()}
    app = apps["checkout-api"]
    assert app["spec"]["source"]["path"] == "charts/checkout-api"
    assert app["spec"]["source"]["helm"]["releaseName"] == "checkout-api"
    assert "valueFiles" not in app["spec"]["source"]["helm"]
    assert app["spec"]["destination"]["namespace"] == "checkout"


def test_rendered_checkout_deployment_probes_root_and_mounts_no_secret():
    values = base_values("checkout-api")
    deployment = render("deployment.yaml", values, chart="checkout-api", release="checkout-api")
    assert deployment["kind"] == "Deployment"
    assert deployment["spec"]["replicas"] == 1
    selector = deployment["spec"]["selector"]["matchLabels"]
    pod_labels = deployment["spec"]["template"]["metadata"]["labels"]
    assert selector == pod_labels
    pod_spec = deployment["spec"]["template"]["spec"]
    assert pod_spec["automountServiceAccountToken"] is False
    assert pod_spec["securityContext"]["runAsNonRoot"] is True
    container = pod_spec["containers"][0]
    assert container["image"].endswith(":0.1.0")
    for probe in ("readinessProbe", "livenessProbe"):
        assert container[probe]["httpGet"] == {"path": "/", "port": "http"}
    assert "args" not in container
    assert "volumeMounts" not in container
    assert "volumes" not in pod_spec
    security = container["securityContext"]
    assert security["allowPrivilegeEscalation"] is False
    assert security["readOnlyRootFilesystem"] is True
    assert security["capabilities"]["drop"] == ["ALL"]
    assert container["resources"]["requests"]["cpu"] == "50m"


def test_rendered_checkout_service_and_account_match_the_deployment():
    values = base_values("checkout-api")
    service = render("service.yaml", values, chart="checkout-api", release="checkout-api")
    deployment = render("deployment.yaml", values, chart="checkout-api", release="checkout-api")
    account = render("serviceaccount.yaml", values, chart="checkout-api", release="checkout-api")
    assert service["spec"]["selector"] == deployment["spec"]["selector"]["matchLabels"]
    port = service["spec"]["ports"][0]
    container_port = deployment["spec"]["template"]["spec"]["containers"][0]["ports"][0]
    assert port["targetPort"] == container_port["name"] == "http"
    assert container_port["containerPort"] == 8080
    assert account["kind"] == "ServiceAccount"
    assert account["automountServiceAccountToken"] is False
    assert deployment["spec"]["template"]["spec"]["serviceAccountName"] == account["metadata"]["name"]


def test_image_update_workflow_opens_a_pr_for_staging_only():
    workflow = load(".github/workflows/update-staging-image.yml")
    assert "repository_dispatch" in workflow[True]
    assert workflow[True]["repository_dispatch"]["types"] == ["platform-api-image"]
    assert workflow[True]["workflow_dispatch"]["inputs"]["tag"]["required"] is True
    assert workflow["permissions"] == {"contents": "write", "pull-requests": "write"}
    steps = workflow["jobs"]["bump"]["steps"]
    bump = next(s for s in steps if s.get("name") == "Bump staging tag")
    assert "scripts/bump-staging-tag.py" in bump["run"]
    assert "charts/platform-api/values-staging.yaml" in bump["run"]
    assert "values-prod.yaml" not in bump["run"]
    pr = next(s for s in steps if s.get("name") == "Open pull request")
    assert pr["if"] == "steps.bump.outputs.changed == 'true'"
    assert "gh pr create" in pr["run"]
    assert "values-prod.yaml" in pr["run"]
    assert "staging-image-" in pr["run"]


def test_rendered_checkout_network_policy_limits_ingress_and_egress():
    values = base_values("checkout-api")
    policy = render("networkpolicy.yaml", values, chart="checkout-api", release="checkout-api")
    deployment = render("deployment.yaml", values, chart="checkout-api", release="checkout-api")
    assert policy["kind"] == "NetworkPolicy"
    assert policy["spec"]["podSelector"]["matchLabels"] == deployment["spec"]["selector"]["matchLabels"]
    assert set(policy["spec"]["policyTypes"]) == {"Ingress", "Egress"}
    ingress = policy["spec"]["ingress"]
    assert len(ingress) == 1
    assert ingress[0]["from"] == [{"podSelector": {}}]
    assert ingress[0]["ports"] == [{"protocol": "TCP", "port": 8080}]
    egress = policy["spec"]["egress"]
    assert len(egress) == 1
    ports = egress[0]["ports"]
    assert {(p["protocol"], p["port"]) for p in ports} == {("UDP", 53), ("TCP", 53)}
