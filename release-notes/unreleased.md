# Unreleased

## Telemetry

- Switch node telemetry to `https://telemetry.counterparty.io` (`gzip` JSON over
  HTTPS with a 3-second timeout), strip host fingerprinting fields (`platform`,
  `uptime`, `dockerized`, `force_enabled`), and remove the `influxdb-client`
  dependency.
- Dispatch block telemetry heartbeats asynchronously so telemetry network
  errors or timeouts never block `receive_rawblock` or report false Sentry
  exceptions.
- Persist `.counterparty-node-uuid` in `DATA_DIR` so containerized nodes keep a
  single anonymous identifier across restarts, and automatically disable
  telemetry when `backend-connect` uses a `.onion` address.
