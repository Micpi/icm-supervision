# ICM Supervision pour Home Assistant

Intégration qui relie un Home Assistant à la plateforme **ICM Supervision** : état du système, mises à jour,
intégrations en erreur, sauvegardes et actions à distance, pour tous les sites depuis un seul tableau de bord.

## Installation

1. Dans HACS : **⋮ → Dépôts personnalisés**, ajoutez `https://github.com/micpi/icm-supervision`,
   catégorie **Intégration**.
2. Installez **ICM Supervision**, puis redémarrez Home Assistant.
3. **Paramètres → Appareils et services → Ajouter une intégration → ICM Supervision.**
4. Saisissez l'adresse de la plateforme, la **clé d'installation** (page « Ajouter un site » de la plateforme)
   et le nom du site.

Le site apparaît aussitôt sur la plateforme. Home Assistant 2025.1 ou plus récent est requis ;
Home Assistant OS est recommandé (versions, modules et redémarrage de la machine passent par le Supervisor).

## Ce qui est remonté

- Versions de Home Assistant, du système et du Supervisor, mises à jour disponibles.
- Processeur, mémoire, disque et température.
- Intégrations en erreur, réparations signalées, entités indisponibles, piles faibles.
- Automatisations désactivées, dernières erreurs du journal.
- État des sauvegardes côté Home Assistant (dernière réussie, prochaine, emplacements).
- Les entités choisies dans les options (alarme, congélateur, onduleur…).
- La liste des intégrations, automatisations et modules, pour suivre ce qui change d'un jour à l'autre.
- Le matériel (machine, clés Zigbee/Z-Wave, passerelles) avec fabricant, modèle et numéro de série.
- La position du Home Assistant, arrondie à 100 m environ, pour la carte des sites.

Les informations du Supervisor sont lues par le client fourni par Home Assistant, et non avec le
jeton `SUPERVISOR_TOKEN` (méthode refusée à partir de Home Assistant 2027.6).

Un contact léger part toutes les 30 secondes, un rapport complet toutes les 5 minutes. C'est
Home Assistant qui contacte la plateforme : aucun port n'est à ouvrir sur le site.

## Sauvegardes vers le NAS ICM

L'intégration ajoute à Home Assistant un emplacement de sauvegarde **NAS ICM** : les sauvegardes sont
envoyées à la plateforme (par la même adresse, en morceaux de 32 Mo avec reprise et contrôle SHA-256),
qui les range dans le dossier du site sur le NAS. Liste, restauration et suppression se font depuis
**Paramètres → Système → Sauvegardes**, comme pour n'importe quel emplacement.

À la première installation, une seule fois :

- **NAS ICM** est ajouté aux sauvegardes automatiques et l'ancien envoi par l'intégration
  **Synology DSM** en est retiré (les sauvegardes déjà présentes sur le NAS restent en place et visibles) ;
- si les sauvegardes automatiques n'étaient pas réglées, elles le sont : chaque jour, chiffrées,
  3 copies conservées.

La **clé de chiffrement** des sauvegardes est transmise au coffre du site sur la plateforme, qui vérifie
ainsi que chaque sauvegarde se déchiffre vraiment et garde les anciennes clés. Seule une empreinte de la
clé circule dans les rapports ; la clé n'est envoyée que lorsqu'elle change.

Ces trois comportements se désactivent dans **Options**. L'emplacement NAS ICM demande une plateforme
3.1 ou plus récente.

Lorsqu'une mise à jour est lancée depuis la plateforme avec « Sauvegarde avant », une sauvegarde complète
est faite d'abord si la mise à jour ne sait pas la faire elle-même (HACS, intégrations…).

## Actions à distance

**Désactivées par défaut** (depuis la version 1.2.0) : cochez « Autoriser les actions à distance » dans
**Options** de l'intégration pour les permettre sur ce site. Une installation antérieure garde son réglage.

Sauvegarde immédiate, vérification et rechargement de la configuration YAML (vérifiée avant), rechargement
d'une intégration, démarrage d'un module ; et, si les **actions sensibles** sont autorisées : redémarrage
ou arrêt d'un module, installation d'une mise à jour, redémarrage de Home Assistant (après vérification de
la configuration) ou de la machine. Chaque action est tracée sur la plateforme (qui, quand, résultat).

## Maintenance par IA

**Désactivée par défaut** (depuis la version 1.4.0) : cochez « Autoriser la maintenance par IA » dans
**Options**, en plus des actions à distance. Une IA connectée à la plateforme peut alors, pour ce site :

- lire les journaux de Home Assistant, du Superviseur, de la machine et des modules ;
- lire l'état et les attributs des entités ;
- lister et lire les fichiers du dossier de configuration ;
- après votre accord sur la plateforme : modifier un fichier de configuration, revenir à une version
  précédente, appeler un service.

Garde-fous appliqués par l'intégration elle-même :

- `secrets.yaml`, `.storage`, `.cloud`, les clés, certificats et bases de données ne sont jamais lus ni
  listés ; les mots de passe et jetons sont masqués dans les journaux, les fichiers, les états et les
  réponses des services ;
- un fichier qui contient un secret en clair n'est pas modifiable : déplacez d'abord le secret dans
  `secrets.yaml` (`!secret`) ;
- avant chaque modification, une copie de l'ancienne version est gardée dans `.icm_backups/` (20 au plus
  par fichier) ; un fichier modifié depuis sa lecture n'est pas écrasé ;
- après la modification d'un fichier YAML, la configuration est vérifiée ; si elle n'est plus valide, le
  fichier est remis comme avant. La modification s'applique au rechargement ou au redémarrage suivant.

## Accès distant et certificat

L'intégration lit toutes les 6 heures la date d'expiration du certificat de l'adresse externe
(`https://…`) et l'état de l'accès distant Home Assistant Cloud, s'il est utilisé. La plateforme alerte
avant l'expiration et si l'accès distant est coupé.

## Sécurité

- La clé d'installation ne sert qu'à l'inscription ; chaque site reçoit ensuite son propre jeton,
  révocable depuis la plateforme.
- Si la plateforme est protégée par Cloudflare Access, ouvrez le chemin `/api/agent/*` (règle *Bypass*)
  ou renseignez un *Service Token* à l'installation.
- Le diagnostic téléchargeable masque le jeton et les secrets.

## Entités créées

- `binary_sensor` **Connexion à la plateforme**
- `sensor` **Dernier contact**
