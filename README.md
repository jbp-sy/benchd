# benchd

Dedicated repository for bench capability service packaging and deployment.

## Current state (phase 1 split)

- Service commands are provided by this repo (`benchd`, `benchd-mcp`).
- Runtime implementation currently delegates to `hardware-tools` benchd modules.
- API compatibility is versioned through `GET /health` (`api_version`, `client_compat`).

## Next extraction milestones

1. Move bench runtime + scenarios + study engine into this repository.
2. Keep `hardware-tools` as operator/UI client package.
3. Maintain explicit compatibility matrix (`hardware-tools` client version ↔ `benchd` API version).
