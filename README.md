<p align="center"><img src="logo.png" alt="Logo Drive Sync" width="120"></p>
<h1 align="center">Drive Sync</h1>
<p align="center">Google Drive pour Ubuntu : fichiers à la demande et synchronisation de dossiers.</p>

## Fonctions

- Jusqu’à 4 comptes Google.
- Accès aux fichiers à la demande, sans tout télécharger.
- Synchronisation dans les deux sens des dossiers choisis.
- rclone inclus, avec un bouton de mise à jour.

## Installation

Ubuntu 64 bits (amd64). Téléchargez [`drive-sync_2_2_amd64.deb`](drive-sync_2_2_amd64.deb), puis, dans le dossier du fichier :

```bash
sudo apt install ./drive-sync_2_2_amd64.deb
```

Lancez ensuite **Drive Sync** depuis les applications. Au premier usage, créez votre ID client Google avec le bouton **Créer mon ID client**.

## Mode d’emploi

Le [mode d’emploi complet (PDF)](mode-emploi-drive-sync.pdf) détaille toutes les étapes.

## À savoir

> [!WARNING]
> La synchronisation va dans les deux sens : supprimer un fichier sur le PC le supprime aussi sur Drive, et inversement.

Les Google Docs, Sheets et Slides ne sont pas copiés par la synchronisation. Ne publiez jamais votre fichier `client_secret*.json`.

## Désinstallation

Utilisez le bouton **Désinstaller Drive Sync** dans l’application, qui supprime aussi les réglages et les accès Google sur ce PC. La commande suivante retire seulement le paquet :

```bash
sudo apt remove drive-sync
```
