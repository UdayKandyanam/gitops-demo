# GitOps Demo

Argo CD app of apps delivery for [platform-api](https://github.com/UdayKandyanam/platform-api), my small self-service API for Kubernetes style workloads. One root Application watches the `apps/` folder in this repo. Each file in that folder is an Application of its own, and each one installs the same Helm chart into a different namespace with different values.

I built this to show the delivery pattern I reach for on a platform team. Git holds the desired state, Argo CD reconciles the cluster toward it, and a promotion is a reviewed change to a values file rather than a command someone ran once and nobody recorded.

Everything here is invented. The namespaces, the image name, and the resource numbers are examples, and no real system is involved.

## Layout

- `argocd/project.yaml` an AppProject named `platform`. It limits this repo to one source repository, four destination namespaces (`argocd`, `platform`, `platform-staging`, `checkout`), and one cluster scoped resource kind, Namespace, which is what `CreateNamespace=true` needs.
- `argocd/root-app.yaml` the root Application. It points at `apps/` in this repo, so adding a service means adding one file there and letting the root app pick it up.
- `apps/platform-api.yaml` the production Application. It installs `charts/platform-api` into the `platform` namespace with `values-prod.yaml`, two replicas and larger resource requests.
- `apps/platform-api-staging.yaml` the same chart into `platform-staging` with `values-staging.yaml`, one replica and smaller requests.
- `apps/checkout-api.yaml` the second service. It installs `charts/checkout-api` into the `checkout` namespace, one replica. The chart wraps the checkout-api sample service from [slo-lab](https://github.com/UdayKandyanam/slo-lab), the one whose `http_requests_total` counter carries the 99.9 percent SLO there.
- `charts/platform-api/` the Helm chart: a Deployment, a Service, a ServiceAccount, and a NetworkPolicy. The container runs as a non root user with a read only root filesystem, all capabilities dropped, and readiness and liveness probes on the `/health` endpoint platform-api already serves. The NetworkPolicy only lets pods in the same namespace reach the container on port 8080, and only lets the pods out for DNS.
- `charts/checkout-api/` the same shape for the second service: a Deployment, a Service, a ServiceAccount, and a NetworkPolicy, with the same hardening and the same network rules. The differences are the ones the service itself dictates: the probes hit `/`, which is the endpoint checkout-api answers on (I checked it live against the slo-lab server, it returns `{"service": "checkout-api", "status": "ok"}`), and there is no Secret mount, since the service reads no keys.
- `scripts/bump-staging-tag.py` the small script the image update workflow runs. It rewrites only the image tag line in `values-staging.yaml`, refuses a tag that is not a plain version, and reports whether anything changed.
- `.github/workflows/update-staging-image.yml` the workflow that opens the staging image pull request. See below.
- `tests/` structural checks that need no cluster. See below.

Both Applications sync on their own with prune and self heal on, so a resource deleted from Git is deleted from the cluster and a hand edit in the cluster is reverted. Both carry the Argo CD resources finalizer, so deleting an Application cleans up what it created.

## How a promotion works

Staging and production run the same chart. The only differences live in `values-staging.yaml` and `values-prod.yaml`: replica count, resource requests and limits, and the image tag. Promoting a release means changing the tag in `values-prod.yaml` in a pull request. The diff is the review, the merge is the deploy, and reverting the commit is the rollback.

The image tag is pinned in both values files. Nothing here tracks `latest`, because a tag that moves on its own makes the state in Git a guess.

## Image updates

When a new platform-api image is published, its release pipeline sends a `repository_dispatch` event of type `platform-api-image` with the tag in the payload, or I run the workflow by hand with the tag as an input. The workflow runs `scripts/bump-staging-tag.py`, which rewrites only the tag line in `values-staging.yaml`, then opens a pull request from a `staging-image-<tag>` branch. If the tag is already the staging tag, no pull request opens. Merging the pull request is the deploy to staging, and promoting that tag to production is a separate pull request against `values-prod.yaml`.

I trigger this from a dispatch event rather than polling a registry, because there is no registry watcher in this repo and a push from the publisher is the honest signal that a new image exists. The workflow never writes to the production values file and never merges anything itself.

```sh
python3 scripts/bump-staging-tag.py charts/platform-api/values-staging.yaml 0.2.0
```

```text
changed=true
```

## Secrets stay out of Git

platform-api reads its API keys from a JSON file at startup. The chart mounts that file from a Secret named `platform-api-keys` that I create outside Git, one per namespace:

```sh
kubectl create secret generic platform-api-keys \
  --namespace platform \
  --from-file=keys.json=./keys.json
```

The chart never creates the Secret and no key material lives in this repo. Rotating keys means updating the Secret and restarting the pods, which is a deliberate act rather than a side effect of a sync.

## Running it

You need a cluster with Argo CD installed, and images your cluster can pull for both services. I have not published an image for either one, so build platform-api from that repo and checkout-api from the `app/` folder in slo-lab, push both to your registry, and set `image.repository` in each chart's `values.yaml` to match.

Then bootstrap the two objects Argo CD cannot create for itself:

```sh
kubectl apply -f argocd/project.yaml
kubectl apply -f argocd/root-app.yaml
```

The root Application creates the staging, production, and checkout Applications, and those create their namespaces and workloads. Create the `platform-api-keys` Secret in the `platform` and `platform-staging` namespaces as shown above, or the platform-api pods wait on the missing volume. checkout-api reads no keys, so it needs no Secret.

## Tests

```sh
python3 -m venv .venv
.venv/bin/pip install pytest pyyaml
.venv/bin/pytest
```

```text
..........................                                                           [100%]
26 passed in 0.29s
```

The tests parse every manifest and cross-check the wiring: the root app points at a folder that exists, every Application uses the `platform` project and a value file that exists in the chart, every destination namespace is allowed by the project, sync is automated with prune and self heal, and the image tag is pinned in every environment. For each chart, the tests substitute the plain value references the templates use, parse the result as YAML, and check that selectors match pod labels, the Service routes to the container port, the probes hit the endpoint the service answers on, the pod runs non root with a read only filesystem, and the NetworkPolicy selects the same pods, allows ingress only from the same namespace on port 8080, and allows egress only for DNS on port 53. For platform-api they also check the keys path in the container args sits under the Secret mount; for checkout-api they check there is no Secret mount at all, since the service reads no keys. The bump script has its own tests, run against a copied values file: the tag changes and nothing else moves, the same tag changes nothing, and a tag that is not a plain version is refused. One structural test reads the image update workflow and checks it triggers on the dispatch event, bumps staging only, and opens the pull request only when the tag changed.

That substitution is not Helm, and I do not pretend otherwise. It covers the references these templates use and fails if any template syntax is left over, which catches the wiring mistakes I care about here. It does not prove Argo CD accepts the Applications or that the chart renders under a real Helm.

## Limits

- No live cluster was involved in building this. There is no Argo CD and no Kubernetes in my build environment, so nothing here has synced against a real cluster. The manifests follow the documented Argo CD and Helm shapes and the tests check them structurally, and that is the honest extent of the verification.
- Two services, one cluster. platform-api runs in two environments and checkout-api in one, and both share the same project and root app. A real estate adds per cluster roots and sync windows, and each of those earns its place only when the simpler version starts to hurt.
- platform-api keeps its state in memory, so two production replicas do not share namespaces or deployments between them. The replica count shows the values mechanism, and a real deployment of that API needs its Kubernetes backend first.
- No ingress, no TLS. The Service is cluster internal on purpose, since exposing the API is a separate decision with its own review.

## License

MIT, see [LICENSE](LICENSE).
