# Install with the official 1.4.1 Helm chart

Use `src/hindsight_access` directly as the Python package. Do not build or install a wheel. Mount the package and its static assets from a ConfigMap named by its content digest in the official API image. The chart must already use a native tenant secret and the public bank schema. Use your own namespace and release name.

```sh
digest=$(LC_ALL=C find src/hindsight_access -maxdepth 1 -type f | LC_ALL=C sort | xargs cat | openssl dgst -sha256 | awk '{print $NF}' | cut -c1-12)
name="hindsight-access-$digest"
kubectl -n hindsight create configmap "$name" --from-file=src/hindsight_access
```

The digest command reads only package files at the top level of `src/hindsight_access`. It ignores `__pycache__` and other subdirectories. The first 12 hex characters keep the ConfigMap name short.

Leave `HINDSIGHT_API_MCP_AUTH_TOKEN` and `HINDSIGHT_API_TENANT_MCP_AUTH_DISABLED` unset. Use the existing Control Plane secret. If the API already inherits `HINDSIGHT_CP_ACCESS_KEY` through `envFrom`, omit the `extraEnv` example. Otherwise replace `existing-control-plane-secret` with your existing Secret name and key. Remove the previous `HINDSIGHT_API_HTTP_ADMIN_KEY` entry when upgrading. Replace the public origin below with your Control Plane origin. Set `extraVolumes` to the ConfigMap name printed by the command above. Merge these fields into the existing `api` mapping and preserve any other entries in each list.

```yaml
api:
  env:
    HINDSIGHT_API_TENANT_EXTENSION: hindsight_access:AccessTenant
    HINDSIGHT_API_MCP_EXTENSION: hindsight_access:AccessMCP
    HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION: hindsight_access:AccessValidator
    HINDSIGHT_API_MCP_STATELESS: "true"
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
        name: hindsight-access-<12-char-digest>
  extraVolumeMounts:
    - name: hindsight-access
      mountPath: /app/api/hindsight_access
      readOnly: true
```

Keep the official Control Plane image. Serve its `/dashboard`, `/logo.png` and `/favicon.png` paths on the same origin. Access serves its own fonts under `/ext/access/fonts/`. The ConfigMap command above includes the WOFF2 files in `binaryData` and their license in `data`.

Check the rendered manifest, then upgrade with your existing chart and merged values. Confirm `/health`, `/ext/access/`, and the native `/mcp` and `/mcp/{bank}/` endpoints on the API service before enabling ingress. Roll back to the previous Helm revision to remove the mount and extension settings. Never uninstall tenant authentication. When you remove the extension, restore `HINDSIGHT_API_TENANT_EXTENSION=hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension` and your previous MCP configuration. Only delete the resources after the release no longer uses them. Because the ConfigMap is named by content digest, a changed package gets a new name. Update `extraVolumes` to trigger an API rollout. Restart both the API and Control Plane after rotating the shared secret.
