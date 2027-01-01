# Install with the official 1.4.1 Helm chart

Build the wheel locally. Mount only its pure Python package and static assets as a versioned ConfigMap in the official API image. The chart must already use a native tenant secret and the public schema. Use your own namespace and release name.

```sh
uv build --wheel
tmp=$(mktemp -d)
unzip -q dist/hindsight_access-0.2.1-py3-none-any.whl 'hindsight_access/*' -d "$tmp"
kubectl -n hindsight create configmap hindsight-access-0-2-1 --from-file="$tmp/hindsight_access"
```

Use the existing Control Plane secret. If the API already inherits `HINDSIGHT_CP_ACCESS_KEY` through `envFrom`, omit the `extraEnv` example. Otherwise replace `existing-control-plane-secret` with your existing Secret name and key. Remove the previous `HINDSIGHT_API_HTTP_ADMIN_KEY` entry when upgrading. Replace the public origin below with your Control Plane origin. Merge these fields into the existing `api` mapping, preserving any other entries in each list.

```yaml
api:
  env:
    HINDSIGHT_API_HTTP_EXTENSION: hindsight_access:Access
    HINDSIGHT_API_HTTP_ORIGIN: https://your-host
  extraEnv:
    - name: HINDSIGHT_CP_ACCESS_KEY
      valueFrom:
        secretKeyRef:
          name: existing-control-plane-secret
          key: HINDSIGHT_CP_ACCESS_KEY
  extraVolumes:
    - name: hindsight-access
      configMap:
        name: hindsight-access-0-2-1
  extraVolumeMounts:
    - name: hindsight-access
      mountPath: /app/api/hindsight_access
      readOnly: true
```

Check the rendered manifest, then upgrade with your existing chart and merged values. Confirm `/health` and `/ext/access/` on the API service before enabling ingress. Roll back to the previous Helm revision to remove the mount and extension. Only delete the resources after the release no longer uses them. For upgrades, use a new ConfigMap name to trigger an API rollout. Restart both the API and Control Plane after rotating the shared secret.
