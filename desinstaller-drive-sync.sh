#!/bin/bash
# Désinstalle Drive Sync, son rclone, ses réglages, ses autorisations locales et son cache.
# Ne touche ni à Google Drive, ni aux dossiers -sync, ni aux autres comptes rclone.
set -u

stop() { echo "$1"; read -rp "Appuyez sur Entrée pour fermer."; exit 1; }

[ "$(id -u)" -ne 0 ] || stop "Lancez ce script sans sudo."
pgrep -u "$(id -u)" -f 'gdrive_sync\.py' >/dev/null && stop "Drive Sync est ouvert : quittez-le d'abord (icône, puis Quitter)."
grep -q -- '-en-ligne fuse\.rclone' /proc/mounts && stop "Un dossier en ligne est encore monté : redémarrez le PC puis relancez."

cache="$HOME/.cache/rclone"
if grep -rqs '"Dirty": *true' "$cache"/vfsMeta/drivesync*; then
  echo "ATTENTION : des fichiers n'ont pas été envoyés sur Drive et seront PERDUS."
  echo "Pour les garder : répondez non, ouvrez Drive Sync et reconnectez le compte."
fi
read -rp "Tout désinstaller ? Tapez OUI : " reponse
[ "$reponse" = "OUI" ] || stop "Annulé, rien n'a été supprimé."

if dpkg -s drive-sync >/dev/null 2>&1; then
  sudo apt remove -y drive-sync || stop "La désinstallation a échoué, rien d'autre n'a été supprimé."
fi

python3 - <<'PY' || stop "Impossible de nettoyer la configuration rclone."
import configparser, pathlib
p = pathlib.Path.home() / ".config/rclone/rclone.conf"
if p.exists():
    c = configparser.ConfigParser(interpolation=None)
    c.read(p)
    for s in ("drivesync", "drivesync2", "drivesync3", "drivesync4"):
        c.remove_section(s)
    with p.open("w") as f:
        c.write(f)
PY

rm -rf "$HOME/.local/share/drive-sync" "$HOME/.config/drive-sync" \
       "$cache"/vfs/drivesync* "$cache"/vfsMeta/drivesync* "$cache"/bisync/drivesync*
rm -f "$HOME/.config/autostart/drive-sync.desktop"

echo "Terminé. Vos fichiers sur Drive et vos dossiers -sync sont conservés."
read -rp "Appuyez sur Entrée pour fermer."
