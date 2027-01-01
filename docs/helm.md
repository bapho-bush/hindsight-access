# Install with the official 1.4.1 Helm chart

Build the wheel locally. Mount only its pure Python package and static assets as a versioned ConfigMap in the official API image. The chart must already use a native tenant secret and the public schema. Use your own namespace and release name.

```sh
uv build --wheel
tmp=$(mktemp -d)
unzip -q dist/hindsight_access-0.1.0-py3-none-any.whl 'hindsight_access/*' -d "$tmp"
kubectl -n hindsight create configmap hindsight-access-0-1-0 --from-file="$tmp/hindsight_access"
openssl rand -hex 32 | tr -d '\n' | kubectl -n hindsight create secret generic hindsight-access-admin --from-file=token=/dev/stdin
```

Retrieve the admin token into your secret manager using an authorized Kubernetes client. Keep the secret separate from Helm values. Merge these fields into the existing `api` mapping, preserving any other entries in each list.

```yaml
api:
  env:
    HINDSIGHT_API_HTTP_EXTENSION: hindsight_access:Access
  extraEnv:
    - name: HINDSIGHT_API_HTTP_ADMIN_KEY
      valueFrom:
        secretKeyRef:
          name: hindsight-access-admin
          key: token
  extraVolumes:
    - name: hindsight-access
      configMap:
        name: hindsight-access-0-1-0
  extraVolumeMounts:
    - name: hindsight-access
      mountPath: /app/api/hindsight_access
      readOnly: true
```

Check the rendered manifest, then upgrade with your existing chart and merged values. Confirm `/health` and `/ext/access/` on the API service before enabling ingress. Roll back to the previous Helm revision to remove the mount and extension. Only delete the resources after the release no longer uses them. For upgrades, use a new ConfigMap name to trigger an API rollout. Restart the API after rotating the admin secret.
