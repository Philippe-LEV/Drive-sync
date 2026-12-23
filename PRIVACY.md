# Politique de confidentialité — Drive sync

**Dernière mise à jour :** 23 décembre 2026

**Drive sync** est une application logicielle libre et open-source (distribuée sous **licence MIT**) conçue pour synchroniser des fichiers entre un système d'exploitation Linux et Google Drive.

La présente politique de confidentialité explique comment **Drive sync** traite vos données et protège votre vie privée.

---

## 1. Nature Open-Source et transparence

Le code source de **Drive sync** est publiquement accessible et auditable sur notre dépôt GitHub. Toute personne peut inspecter le fonctionnement exact de l'application et vérifier qu'aucune collecte cachée de données n'est effectuée.

---

## 2. Données auxquelles l'application accède

Pour permettre la synchronisation de vos fichiers, **Drive sync** utilise le protocole officiel **Google OAuth 2.0** et sollicite uniquement les autorisations nécessaires à son fonctionnement :

* **Informations de profil de base :** Votre adresse e-mail Google, utilisée uniquement pour afficher et identifier le compte connecté dans l'interface de l'application.
* **Accès aux fichiers Google Drive :** L'autorisation de lire, télécharger, téléverser, modifier et supprimer les fichiers et dossiers situés dans votre espace Google Drive afin d'exécuter les tâches de synchronisation que vous configurez.

---

## 3. Utilisation des données (Engagement « Limited Use » de Google)

Les informations et fichiers accessibles via les API Google sont utilisés **exclusivement** pour exécuter la synchronisation locale demandée par l'utilisateur :

* Comparaison des métadonnées (dates de modification, tailles, sommes de contrôle) pour détecter les ajouts, modifications ou suppressions.
* Transfert des fichiers entre votre machine Linux et votre compte Google Drive.

**Engagements stricts :**
* **Aucune collecte externe :** L'auteur et les contributeurs du projet ne collectent, ne reçoivent et ne consultent jamais vos fichiers, vos identifiants ou vos données personnelles.
* **Aucun partage ni revente :** Vos données ne sont jamais vendues, louées ou transmises à des tiers, des régies publicitaires ou des outils d'analyse.
* **Conformité Google :** L'utilisation et le transfert par **Drive sync** des informations reçues des API Google respectent la *Politique relative aux données utilisateur des services API Google* (*Google API Services User Data Policy*), y compris les exigences d'utilisation limitée (*Limited Use*).

---

## 4. Stockage local et sécurité

* **Architecture 100 % locale :** **Drive sync** s'exécute directement sur votre ordinateur Linux. Vos fichiers transitent uniquement entre votre système local et les serveurs de Google via des connexions chiffrées (HTTPS / TLS), sans passer par aucun serveur intermédiaire.
* **Stockage des jetons OAuth :** Les jetons d'accès et de rafraîchissement fournis par Google sont enregistrés exclusivement en local sur votre machine (via le gestionnaire de secrets du système ou dans le répertoire de configuration local de l'utilisateur).
* **Journaux (Logs) :** Les éventuels journaux d'activité ou d'erreurs générés par l'application restent strictement stockés en local sur votre disque dur et ne sont jamais envoyés automatiquement à distance.

---

## 5. Contrôle, révocation et suppression des données

Vous gardez un contrôle total sur vos données à tout moment :

* **Révocation de l'accès :** Vous pouvez retirer l'autorisation accordée à **Drive sync** à tout moment depuis les paramètres de votre compte Google (*Compte Google > Sécurité > Vos connexions à des applications et services tiers*).
* **Suppression locale :** La suppression des fichiers de configuration locaux de l'application (ou sa désinstallation) efface immédiatement et définitivement les jetons d'authentification et préférences enregistrés sur votre ordinateur.

---

## 6. Logiciel fourni « en l'état » (Licence MIT)

Conformément aux termes de la **licence MIT**, le logiciel **Drive sync** est fourni « en l'état », sans garantie d'aucune sorte. Si vous compilez ou utilisez une version modifiée du code source par un tiers, veuillez vérifier que les identifiants OAuth utilisés proviennent d'une source de confiance.

---

## 7. Contact et dépôt officiel

Pour toute question relative à la confidentialité, pour signaler une faille de sécurité ou pour consulter le code source :

* **Dépôt GitHub :** [URL de votre dépôt GitHub]
* **Contact mainteneur :** [Votre adresse e-mail]
