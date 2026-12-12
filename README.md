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

Un contact léger part toutes les 30 secondes, un rapport complet toutes les 5 minutes. C'est
Home Assistant qui contacte la plateforme : aucun port n'est à ouvrir sur le site.

## Actions à distance

Sauvegarde immédiate, vérification de la configuration, rechargement d'une intégration, démarrage d'un
module ; et, si les **actions sensibles** sont autorisées : redémarrage ou arrêt d'un module, installation
d'une mise à jour, redémarrage de Home Assistant (après vérification de la configuration) ou de la machine.

Les deux niveaux se désactivent dans **Options** de l'intégration.

## Sécurité

- La clé d'installation ne sert qu'à l'inscription ; chaque site reçoit ensuite son propre jeton,
  révocable depuis la plateforme.
- Si la plateforme est protégée par Cloudflare Access, ouvrez le chemin `/api/agent/*` (règle *Bypass*)
  ou renseignez un *Service Token* à l'installation.
- Le diagnostic téléchargeable masque le jeton et les secrets.

## Entités créées

- `binary_sensor` **Connexion à la plateforme**
- `sensor` **Dernier contact**
