# Metaflow Service

Platform Metaflow metadata is a Signals service in namespace `metaflow`.
Gaius does not deploy it and does not patch its Service. When the ping
fails, Signals remediates:

```bash
# in ~/local/src/wxs/signals
just metaflow-platform
```

A healthy service answers:

```bash
curl -sf http://127.0.0.1:30180/ping
```

The pod does not use the host network. Thinking's vLLM and Foundry keep
their host ports. The metadata container reaches Signals Postgres through
the `signals-postgres` Service in `ns/metaflow`. That is Signals talking
to Signals' devenv Postgres, not another project's database.

`scripts/processes/metaflow-port-forwards.sh` only forwards the UI, and
only after a Ready pod exists in `ns/metaflow`.

The Tilt chart under `infra/tilt/` is not this service. Namespace
`aegir-metaflow` is not the system of record.
