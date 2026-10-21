#!/bin/bash
# Garante que os shares SMB da Sao Judas (via Tailscale) estejam montados.
#
# Por que: o Tailscale pode reconectar o no do servidor de arquivos depois que
# o systemd ja montou o share. Nesse caso a sessao SMB morre e o ponto de
# montagem fica orfao, precisando ser refeito.
#
# Executado por sjudas-mount-check.timer (a cada 2 minutos).
set -u

for m in /mnt/sjudas-onedrive /mnt/sjudas-projects; do
    if ! mountpoint -q "$m"; then
        unit="$(systemd-escape --path --suffix=mount "$m")"
        systemctl reset-failed "$unit" >/dev/null 2>&1 || true
        if systemctl start "$unit" >/dev/null 2>&1; then
            logger -t sjudas-mounts "remount de $m executado ($unit)"
        else
            logger -t sjudas-mounts "falha ao remontar $m ($unit)"
        fi
    fi
done
