---
title: Persistência do histórico do Claude no devcontainer
type: note
tags:
- devcontainer
- claude-code
permalink: docuparser/decisions/persistencia-do-historico-do-claude-no-devcontainer
---

# Persistência do histórico do Claude no devcontainer

O `~/.claude` do container (`/home/vscode/.claude`) é um bind mount de `~/.claude-devcontainers/docuparser` no host (WSL), definido em `.devcontainer/devcontainer.json` (`mounts` + `initializeCommand` que cria a pasta). Assim, recriar o devcontainer não apaga as conversas (`projects/-docuparser/*.jsonl`), o file-history nem as credenciais.

## Observations
- [decision] Histórico do Claude Code fica no host, montado no container #devcontainer
- [fact] `~/.claude.json` (fora de `~/.claude`) NÃO é persistido; o onboarding pode reaparecer após um rebuild, mas o login fica salvo em `.credentials.json`
- [fact] Em 2026-11-27 as 32 conversas anteriores foram recuperadas com `docker cp` do container parado; o backup bruto está em `~/claude-backup-docuparser-container-20261127-2228` no host
