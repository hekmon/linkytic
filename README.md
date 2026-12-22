# Linky TIC - Support Linky dans Home Assistant

[![Validate with hassfest](https://github.com/hekmon/linkytic/actions/workflows/hassfest.yaml/badge.svg)](https://github.com/hekmon/linkytic/actions/workflows/hassfest.yaml)
[![Validate with HACS](https://github.com/hekmon/linkytic/actions/workflows/hacs.yaml/badge.svg)](https://github.com/hekmon/linkytic/actions/workflows/hacs.yaml)

<p align="center">
  <img width="256" height="256" src="./custom_components/linkytic/brand/icon.png">
</p>

Cette intégration pour Home Assistant ajoute le support des Linky au travers de n'importe quelle connection série en provenance du module TIC (Télé Information Client) du compteur Linky. [Exemple sous Home Assistant](./res/SCR-20221223-ink.png).

## Matériel supporté 📠

L'intégration repose sur le module [serialx](https://puddly.github.io/serialx/) pour le transport des données. Tout matériel capable d'interfacer la liaison TIC vers un flux de données numérique série peut être utilisé : l'intégration lit le TIC sur tout port que serialx sait ouvrir. Les tests n'utilisent aucun matériel réel (voir « Limites connues »).

Voici une liste (non-exhaustive) de module TIC/série testé par la communauté :

- [LiXee TIC-DINv2.0](https://lixee.fr/produits/45-tic-din-3770014375070.html), validé par [@Zehir](https://github.com/hekmon/linkytic/issues/65#issuecomment-3719982889);
- [Téléinfo 1 compteur USB rail DIN de Cartelectronic](https://www.cartelectronic.fr/teleinfo-compteur-enedis/17-teleinfo-1-compteur-usb-rail-din-3760313520028.html), validé par un [utilisateur](https://github.com/hekmon/linkytic/issues/2#issuecomment-1364535337);
- [Circuit à faire soi-même](https://miniprojets.net/index.php/2019/06/28/recuperer-les-donnees-de-son-compteur-linky/), nécessitant peu de composants, validé par un [utilisateur](https://github.com/hekmon/linkytic/pull/4#issuecomment-1368877730).
- [Autre article avec un circuit similaire](https://hallard.me/pitinfov12/)
- [Module Micro Téléinfo V3.0](https://github.com/hallard/uTeleinfo) à fabriquer soi-même ou pré-assemblé sur [Tindie](https://www.tindie.com/products/28873/).
- [Teleinfo ADTEK](https://doc.eedomus.com/view/T%C3%A9l%C3%A9info_USB_ADTEK) attention cependant [le baudrate ne semble pas standard](https://github.com/hekmon/linkytic/issues/40).
- et certainement bien d'autres !

🛜 En plus du matériel connecté directement à votre serveur, serialx supporte de nombreux transports séries à distance tels que `TCP`, `RFC2217` et `ESPHome`. Le dossier [serialserver](./serialserver) montre un exemple de retransmission série sur TCP/IP. Ces transports à distance ne sont pas testés avec du matériel réel (voir « Limites connues »).

⚠️ Cette intégration n'est **pas** comptatible avec les modules Zigbee ! ⚠️

Théoriquement cette intégration est compatible avec les compteurs pré Linky qui possèdent un module TIC en choisissant le mode historique. Mais n'en ayant aucun dans mon entourage, je n'ai pas pu le vérifier (voir « Compteurs « Bleu » : sortie en veille » et « Limites connues »).

## Informations remontées 🚀

Cette intégration va lire de manière continue les informations envoyées sur le TIC et stocker en mémoire la dernière valeur lue pour chacun des compteurs. Ensuite, Home Assistant viendra régulièrement lui même "récolter" les valeurs des différents sondes que l'intégration lui a déclaré. La fréquence observée semble être de 30 secondes. C'est largement suffisement pour la très grande majoritée des sondes.

Cependant, certaines sondes peuvent avoir de la valeur dans leur "instantanéité" (relative). Pour cela, l'intégration possède une option "temps réel" qui peut être activée. Celle-ci ne passera pas toutes les sondes en temps réel mais seulement celles pour qui cela peut avoir du sens (voir ci-dessous). Cette option temps réel notifiera Home Assistant qu'une nouvelle valeure est prête à être lue et lui demandera de venir la lire (et l'enregistrer) au plus vite à la différence des autres sondes dont les valeurs sont récupérées par Home Assistant, à son rythme.

L'option s'appelle « Mode temps réel pour les capteurs compatibles ⚠️ » (voir la fin de « Activation et configuration dans Home Assistant »). Elle est désactivée tant que vous ne l'activez pas. Elle s'applique dès la trame suivante, sans recharger l'intégration.

Suivant la configuration que vous choisirez pour votre installation vous trouverez dans ce fichier dans la liste des sondes avec les annotations suivantes:

- \* sonde compatible avec le mode temps réel: si celui-ci est activé par l'utilisateur, les mises à jours seront bien plus fréquentes (dès qu'elles sont lues sur la connection série)
- \*\* sonde dont le mode temps réel est forcé même si l'utilisateur n'a pas activé le mode temps réèl dans le cas où la valeur de la sonde est importante et/ou éphémère

### Entités communes aux deux modes

Quelle que soit la configuration, l'intégration crée aussi :

- un capteur « Indicateur de qualité de liaison » (diagnostic) : la moyenne glissante, en pourcent, des groupes d'information reçus qui étaient valides (100 % : tous);
- un capteur binaire « Connectivité du lien série » (diagnostic).

### Mode historique

Le mode historique existait déjà avant Linky : c'est celui dans lequel la TIC d'un compteur communicant est activée par défaut (voir « Mode TIC du compteur »).

#### Compteurs mono-phasé

Les 23 champs des compteurs mono-phasé configurés en mode historique sont supportés:

- `ADCO` Adresse du compteur (avec parsing EURIDIS en attributs étendus et périphérique agrégateur sous Home Assistant)
- `OPTARIF` Option tarifaire choisie
- `ISOUSC` Intensité souscrite
- `BASE` Index option Base
- `HCHC` Index option Heures Creuses - Heures Creuses
- `HCHP` Index option Heures Creuses - Heures Pleines
- `EJPHN` Index option EJP - Heures Normales
- `EJPHPM` Index option EJP - Heures de Pointe Mobile
- `BBRHCJB` Index option Tempo - Heures Creuses Jours Bleus
- `BBRHPJB` Index option Tempo - Heures Pleines Jours Bleus
- `BBRHCJW` Index option Tempo - Heures Creuses Jours Blancs
- `BBRHPJW` Index option Tempo - Heures Pleines Jours Blancs
- `BBRHCJR` Index option Tempo - Heures Creuses Jours Rouges
- `BBRHPJR` Index option Tempo - Heures Pleines Jours Rouges
- `PEJP` Préavis Début EJP (30 min)
- `PTEC` Période Tarifaire en cours
- `DEMAIN` Couleur du lendemain
- `IINST` Intensité Instantanée\*
- `ADPS` Avertissement de Dépassement De Puissance Souscrite\*\*
- `IMAX` Intensité maximale appelée
- `PAPP` Puissance apparente\*
- `HHPHC` Horaire Heures Pleines Heures Creuses
- `MOTDETAT` Mot d'état du compteur

#### Compteurs tri-phasés

Les champs des compteurs triphasés configurés en mode historique sont supportés (les trames courtes sont celles que le compteur émet pendant un dépassement de l'intensité de réglage et pendant la minute qui suit) :

- `ADCO` Adresse du compteur (avec parsing EURIDIS en attributs étendus et périphérique agrégateur sous Home Assistant)
- `OPTARIF` Option tarifaire choisie
- `ISOUSC` Intensité souscrite
- `BASE` Index option Base
- `HCHC` Index option Heures Creuses - Heures Creuses
- `HCHP` Index option Heures Creuses - Heures Pleines
- `EJPHN` Index option EJP - Heures Normales
- `EJPHPM` Index option EJP - Heures de Pointe Mobile
- `BBRHCJB` Index option Tempo - Heures Creuses Jours Bleus
- `BBRHPJB` Index option Tempo - Heures Pleines Jours Bleus
- `BBRHCJW` Index option Tempo - Heures Creuses Jours Blancs
- `BBRHPJW` Index option Tempo - Heures Pleines Jours Blancs
- `BBRHCJR` Index option Tempo - Heures Creuses Jours Rouges
- `BBRHPJR` Index option Tempo - Heures Pleines Jours Rouges
- `PEJP` Préavis Début EJP (30 min)
- `PTEC` Période Tarifaire en cours
- `DEMAIN` Couleur du lendemain
- `PPOT` Présence des potentiels
- `IINST1` Intensité Instantanée (phase 1) \*pour les trames longues \*\*pour les trames courtes
- `IINST2` Intensité Instantanée (phase 2) \*pour les trames longues \*\*pour les trames courtes
- `IINST3` Intensité Instantanée (phase 3) \*pour les trames longues \*\*pour les trames courtes
- `IMAX1` Intensité maximale (phase 1)
- `IMAX2` Intensité maximale (phase 2)
- `IMAX3` Intensité maximale (phase 3)
- `PMAX` Puissance maximale triphasée atteinte
- `PAPP` Puissance apparente\*
- `HHPHC` Horaire Heures Pleines Heures Creuses
- `MOTDETAT` Mot d'état du compteur
- `ADIR1` Avertissement de Dépassement d'intensité de réglage (phase 1) \*\*trames courtes uniquement
- `ADIR2` Avertissement de Dépassement d'intensité de réglage (phase 2) \*\*trames courtes uniquement
- `ADIR3` Avertissement de Dépassement d'intensité de réglage (phase 3) \*\*trames courtes uniquement

### Mode standard

Le mode standard transmet les données du mode historique à un débit plus élevé (9600 bauds) et dans un format différent, avec des données supplémentaires (Enedis-NMO-CF_060E, pages 4 et 5 du PDF). Les champs suivants sont supportés, avec les mêmes annotations que ci-dessus. Les champs sans étiquette propre sont repérés par leur nom dans Home Assistant.

#### Tous les compteurs en mode standard

- `ADSC` Adresse du compteur (avec parsing EURIDIS en attributs étendus et périphérique agrégateur sous Home Assistant)
- `VTIC` Version de la TIC
- `DATE` Date
- `NGTF` Nom du calendrier tarifaire fournisseur
- `LTARF` Libellé tarif fournisseur en cours
- `EAST` Energie active soutirée totale
- `EASF01`, `EASF02`, `EASF03`, `EASF04`, `EASF05`, `EASF06`, `EASF07`, `EASF08`, `EASF09` Energie active soutirée fournisseur, index 01 à 09
- `EASD01`, `EASD02`, `EASD03`, `EASD04` Energie active soutirée distributeur, index 01 à 04
- `IRMS1` Courant efficace, phase 1\*
- `URMS1` Tension efficace, phase 1\*
- `PREF` Puissance app. de référence
- `PCOUP` Puissance app. de coupure
- `SINSTS` Puissance app. instantanée soutirée\*
- `SMAXSN` Puissance app. max. soutirée n\*
- `SMAXSN-1` Puissance app. max. soutirée n-1\*
- `CCASN` Point n de la courbe de charge active soutirée
- `CCASN-1` Point n-1 de la courbe de charge active soutirée
- `UMOY1` Tension moyenne, phase 1\*
- `DPM1`, `DPM2`, `DPM3` Début pointe mobile 1 à 3
- `FPM1`, `FPM2`, `FPM3` Fin pointe mobile 1 à 3
- `MSG1` Message court
- `MSG2` Message ultra court
- `PRM` Point de livraison (PRM)
- `RELAIS` Relais
- `NTARF` Numéro de l’index tarifaire en cours
- `NJOURF` Numéro du jour en cours calendrier fournisseur
- `NJOURF+1` Numéro du prochain jour calendrier fournisseur
- `PJOURF+1` Profil du prochain jour calendrier fournisseur
- `PPOINTE` Profil du prochain jour de pointe
- `STGE` Registre de statuts, que l'intégration décode aussi en champs sans étiquette propre :
  - capteurs : « Statut organe de coupure », « Statut tarif contrat fourniture », « Statut tarif contrat distributeur », « Statut communication Euridis », « Statut CPL », « Couleur du jour », « Couleur du lendemain », « Préavis pointes mobiles », « Pointe mobile »;
  - capteurs binaires : « Contact sec », « Cache borne distributeur », « Surtension », « Dépassement de la puissance de référence », « Producteur », « Sens énergie active », « Horloge », « Mode TIC », « Synchronisation CPL ».

#### Compteurs triphasés en mode standard

En plus des champs ci-dessus, quand la case `Triphasé` est cochée :

- `IRMS2`, `IRMS3` Courant efficace, phases 2 et 3\*
- `URMS2`, `URMS3` Tension efficace, phases 2 et 3\*
- `SINSTS1`, `SINSTS2`, `SINSTS3` Puissance app. instantanée soutirée, phases 1 à 3\*
- `SMAXSN1`, `SMAXSN2`, `SMAXSN3` Puissance app. max. soutirée n, phases 1 à 3\*
- `SMAXSN1-1`, `SMAXSN2-1`, `SMAXSN3-1` Puissance app. max. soutirée n-1, phases 1 à 3\*
- `UMOY2`, `UMOY3` Tension moyenne, phases 2 et 3\*

#### Producteurs en mode standard

En plus des champs ci-dessus, quand la case `Mode producteur (seulement pour le mode standard)` est cochée :

- `EAIT` Energie active injectée totale
- `ERQ1`, `ERQ2`, `ERQ3`, `ERQ4` Energie réactive Q1 à Q4 totale
- `SINSTI` Puissance app. instantanée injectée\*
- `SMAXIN` Puissance app. max. injectée n\*
- `SMAXIN-1` Puissance app. max. injectée n-1\*
- `CCAIN` Point n de la courbe de charge active injectée
- `CCAIN-1` Point n-1 de la courbe de charge active injectée

### Liaison perdue ou silencieuse

Après une perte de la connexion (le périphérique disparaît, ou le pair réseau ferme la connexion) ou après 30 secondes sans trame valide du compteur configuré :

- le capteur binaire « Connectivité du lien série » passe à « Déconnecté » (`off` dans une automatisation, comme « Connecté » est `on`), et toutes les autres entités deviennent indisponibles, l'indicateur de qualité de liaison compris ;
- un seul avertissement est écrit dans les logs, qui dit pourquoi : connexion perdue, ou 30 secondes sans trame ;
- l'intégration ferme le port et le rouvre d'elle-même, sans recharger l'entrée : la première tentative a lieu 5 secondes après, puis chaque attente est le double de la précédente, comptée depuis la fin de la tentative précédente, jusqu'à 60 secondes. Les tentatives continuent jusqu'à ce que l'une réussisse ou que l'intégration cesse de surveiller la liaison (par exemple quand l'entrée est déchargée ou que Home Assistant s'arrête) ;
- à la prochaine trame valide du compteur configuré, le capteur repasse à « Connecté », l'indicateur de qualité de liaison et les entités dont la valeur figure dans cette trame redeviennent disponibles et affichent leur valeur, et un message d'information est écrit dans les logs. Si des trames d'un autre compteur sont arrivées entre-temps, un second message d'information est écrit. Par défaut, les logs de Home Assistant ne gardent que les avertissements et les erreurs : ces messages n'y figurent qu'à partir du niveau `info`.

Quand le port ne peut pas être ouvert au démarrage de l'entrée, Home Assistant réessaie le démarrage, et le capteur « Connectivité du lien série » est indisponible, et non « Déconnecté ».

### Un autre compteur sur le port

- Quand l'intégration fonctionne et que des trames d'un autre compteur arrivent (numéro de série différent), elles sont ignorées : les valeurs restent celles d'avant. Un seul avertissement est écrit dans les logs, qui invite à vérifier le câblage de la liaison TIC et le port série configuré. Il n'est répété qu'après qu'une trame du compteur attendu a de nouveau été enregistrée. Si aucune trame du compteur configuré n'arrive pendant 30 secondes, ce qui est décrit dans « Liaison perdue ou silencieuse » s'applique : les valeurs d'avant disparaissent alors.
- Quand, au démarrage de l'entrée, le compteur lu n'est pas celui qui a été configuré, l'entrée échoue avec une erreur, écrite dans les logs, et Home Assistant ne la réessaie pas : elle reste en erreur jusqu'à ce que vous la rechargiez ou la supprimiez (un redémarrage de Home Assistant configure l'entrée de nouveau).

<a id="installation"></a>

## Installation ⚙️

Le mode de la TIC du compteur, standard ou historique, peut être vérifié en consultant l'afficheur du compteur, mais cet affichage peut changer selon la programmation du compteur (Enedis-NOI-CPT_54E, pages 6 et 7 du PDF).

### Mode TIC du compteur

La TIC d'un compteur communicant a deux modes de fonctionnement, historique et standard. Elle est en mode historique par défaut et ne peut pas être désactivée. Le passage de l'un à l'autre se demande à Enedis, pour un compteur communicant BT ≤ 36 kVA, par le fournisseur titulaire du point de connexion, et Enedis programme le compteur à distance (note Enedis [Enedis-NMO-CF_060E](https://www.enedis.fr/media/2122/download), pages 1, 4 et 5 du PDF).

Le champ `Mode TIC` de l'intégration doit correspondre au mode du compteur. Si le compteur change de mode après que vous l'avez ajouté, l'entrée configurée ne lit plus son compteur : elle garde le mode choisi à l'ajout. À chaque chargement de l'entrée (par exemple au démarrage de Home Assistant), la lecture échoue et Home Assistant réessaie indéfiniment. Pour en sortir, supprimez l'entrée puis ajoutez de nouveau le compteur avec le bon mode. Ce comportement n'est pas vérifié sur un vrai compteur.

### Compteurs « Bleu » : sortie en veille

Sur les compteurs « Bleu » électroniques monophasé (CBEMM) et triphasé (CBETM), la sortie de télé-information est programmable selon trois options : « veille », « métrologie » ou « télé-information » (spécification du mode historique Enedis-MOP-CPT_007E, `res/Enedis-MOP-CPT_007E.pdf`, pages 26 et 32 du PDF). En « veille », le compteur n'émet qu'une trame réduite qui ne contient que son numéro de série (`ADCO`) : les autres valeurs restent vides. L'intégration a besoin de l'option « télé-information ». La spécification ne dit pas qui programme la sortie ni comment. Ce point n'est pas vérifié sur un vrai compteur.

### Raccordement à la prise TIC du compteur Linky

La plupart des modules TIC peuvent se raccorder à la prise Linky par un cable quelconque. Le circuit d'information se fait via les bornes I1 et I2 (pas de polarité). Enedis donne quelques informations sur les charactéristiques électiques du bus :

> Pour assurer son bon fonctionnement et le respect des caractéristiques électriques, la longueur maximale du bus d’information
> ne doit pas dépasser les 500 m (topologie quelconque).
> Les bornes de connexion du bus d'information consommateur font l’objet d’un isolement galvanique de l'électronique
> d'émission à l'intérieur des compteurs. L'électronique interne des appareils récepteurs fait l’objet d’un isolement galvanique du
> bus pour permettre le raccordement simultané de plusieurs récepteurs sur un même bus. L'objet de cette prescription est
> d'éviter les transits de courants de mode commun entre récepteurs.
> Le câble de raccordement est un câble téléphonique intérieur de type :
>
> - paire torsadée simple avec écran aluminium et conducteur de drain,
> - conducteur monobrin en cuivre étamé de diamètre 0,5 mm,
> - isolant PVC.
>
> [...]

§5.1 [Enedis-NOI-CPT_54E](./res/Enedis-NOI-CPT_54E.pdf)

Le bus TIC utilise une liaison simplex avec signal de porteuse. La qualité de la liaison (capacité du récepteur à correctement recevoir les données transmises) est très dépendante du cable utilisé (longueur et type).

Si vous recontrez des problèmes de réception des informations (liaison instable), il est fort à parier que le bus souffre d'interférences électromagnétiques. L'utilisation d'un cable téléphonique (Cat3) ou supérieur, avec paire torsadée et blindage, tel que recommandé par Enedis, permet généralement d'obtenir une liaison parfaitement stable. Certains récepteurs possèdent une résistance de terminaison variable qui peut être accordée pour limiter les réflexions électromagnétiques.

Pour des distances courtes (par exemple module dans la même gaine technique), torsader soi-même deux conducteurs suffit à réaliser une liaison stable. Un exemple de bon raccord est :

![TIC link](./res/TIC_twisted_pair.png "Raccordement TIC avec une paire torsadée")

### Configuration du module

Une fois que votre module TIC est installé et connecté à votre compteur ainsi qu'un votre box domotique au travers de son cable USB, vous devriez voir apparaitre le périphérique `/dev/ttyUSB0` (ou `/dev/ttyUSB1` si vous aviez déjà une `/dev/ttyUSB0`).

Exemple de configuration pour le module de [LiXee](https://faire-ca-soi-meme.fr/domotique/2016/09/12/module-teleinformation-tic/):

- Mode historique

```bash
stty -F /dev/ttyUSB0 1200 sane evenp parenb cs7 -crtscts
```

- Mode standard

```bash
stty -F /dev/ttyUSB0 9600 sane evenp parenb cs7 -crtscts
```

Vérifiez que celui-ci fonctionne correctement en lancant la commande (Ctrl+C pour quitter):

```bash
cat /dev/ttyUSB0
```

Vous devriez voir défiler les informations du TIC.

### Téléchargement

Version minimale de Home Assistant : 2026.11.1.

Choississez l'une des 2 méthodes.

#### Avec HACS

[![Ouvre votre instance Home Assistant et ajoute un dépôt dans la boutique communautaire Home Assistant.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=hekmon&repository=linkytic&category=integration)

Plus d'informations sur HACS [ici](https://hacs.xyz/).

#### Manuellement

Dans la page des [releases](https://github.com/hekmon/linkytic/releases) sélectionnez la version que vous souhaitez et téléchargez l'archive zip.

Copiez le dossier `custom_components/linkytic` dans votre dossier de configuration Home Assistant. Vous devriez maintenant avoir le dossier `/votre/config/dir/custom_components/linkytic` si vous avez `/votre/config/dir/configuration.yaml`.

Redémarrez votre Home Assistant !

### Activation et configuration dans Home Assistant

Une fois Home Assistant redémarré, allez dans: `Paramètres -> Appareils et services -> Ajouter une intégration`. Dans la fenêtre modale qui s'ouvre, cherchez `linky` et sélectionnez l'intégration s'appelant `Linky TIC` dans la liste (une petite icône d'un carton ouvert avec un texte de survol indiquant `Intégration personnalisée` devrait se trouver sur la droite).

Vous devriez passer sur le formulaire d'installation vous présentant les 4 champs suivants, dans cet ordre :

- `Chemin/Adresse vers le périphérique série` Ici renseignez le chemin de votre périphérique USB testé précédement. Le champ est rempli par default avec la valeur `/dev/ttyUSB0`: Il ne s'agit pas d'une auto détection mais simplement d'une valeur courante. Il est aussi possible d'utiliser une URL supportée par [serialx](https://puddly.github.io/serialx/), ce qui peut s'avérer utile si le port série est connecté sur un appareil distant (voir « Formes de port acceptées » ci-dessous).
- `Mode TIC` Choississez entre `Historique` (valeur par défaut) et `Standard`. Il doit correspondre au mode actuel de votre compteur (voir « Mode TIC du compteur »). Plus de détails sur ces 2 modes en début de ce document.
- `Mode producteur (seulement pour le mode standard)` À cocher si vous avez un abonnement producteur. Décochée par défaut. Elle n'a d'effet qu'en mode standard.
- `Triphasé` À cocher si votre compteur est un compteur... triphasé. Décochée par défaut.

#### Formes de port acceptées

- Un chemin de périphérique : `/dev/ttyUSB0`.
- Une URL réseau, dont l'hôte et le port sont tous deux obligatoires pour les trois premières :
  - `socket://192.168.1.10:2000`
  - `tcp://192.168.1.10:2000`
  - `rfc2217://192.168.1.10:2217`
  - `esphome://192.168.1.20/nom-du-port` : cette forme nécessite le paquet Python `aioesphomeapi`. Sans lui, le formulaire affiche l'erreur `cannot_connect`.

Les formes réseau ne sont pas testées avec du matériel réel (voir « Limites connues »).

#### Validation et erreurs

Validez et patientez pendant le temps du test. Celui-ci va tenter d'ouvrir le port désigné (l'ouverture d'un port réseau peut prendre son propre temps), puis, une fois le port ouvert, attendre jusqu'à 10 secondes que le compteur envoie un numéro de série valide (12 chiffres). En cas d'erreur, celle-ci vous sera retourné à l'écran de configuration avec l'un des messages suivants. Sinon, votre nouvelle intégration est prête et disponible dans la liste des intégrations de la page où vous vous trouvez.

- `cannot_connect`, « Erreur de connexion (vérifiez les logs) » : le port n'a pas pu être ouvert. Par exemple, le chemin n'existe pas, l'accès est refusé, ou l'hôte réseau refuse la connexion.
- `cannot_read`, « La connexion série a été ouverte avec succès mais une erreur est survenue pendant la lecture (vérifiez les logs) » : aucun numéro de série valide n'est arrivé dans les 10 secondes qui suivent l'ouverture, ou l'ouverture d'un port réseau a expiré. Par exemple, le module n'est pas relié au compteur, le compteur est dans l'autre mode TIC, ou l'hôte accepte la connexion mais n'envoie rien. Un hôte réseau injoignable peut donner `cannot_connect` ou `cannot_read`, selon ce que le système sait de lui à ce moment.
- `unknown`, « Erreur inattendue » : toute autre erreur. L'erreur est détaillée dans les logs.
- `already_configured`, « Le périphérique est déjà configuré » (le formulaire s'arrête) : un compteur de même numéro de série est déjà configuré, quel que soit son port.
- `already_in_progress`, « La configuration est déjà en cours. Veuillez terminer la configuration actuelle avant de recommencer. » (le formulaire s'arrête) : un autre formulaire est ouvert en même temps pour le même compteur.

Pour ceux intéressé par le mode "temps réel", localisez l'intégration Linky TIC dans les tuiles de la page et cliquez sur `Configurer`.

## Limites connues

Ce qui n'est pas garanti, en plus de ce qui précède.

### Ce qui est vérifié, et ce qui ne l'est pas

- Les tests ont été exécutés sur Home Assistant 2026.11.1 et serialx 1.15.1 seulement : les autres versions ne sont pas vérifiées.
- Les compteurs réels, les adaptateurs réels et les transports réseau (`socket://`, `tcp://`, `rfc2217://`, `esphome://`) ne sont pas vérifiés : les tests utilisent des ports série simulés et les captures du dépôt.

### Mise à jour depuis une version v2

- Les installations en YAML (domaine `lixeeticdin`) ne sont pas migrées : le compteur se configure comme un nouveau compteur, comme avec la v2.
- Tant que le compteur n'est pas lisible, l'entrée n'est pas migrée et ses entités restent indisponibles, pendant que Home Assistant réessaie.
- Un retour à une version antérieure puis un nouveau passage à la v3 ne sont pas couverts : les registres modifiés par le retour en arrière ne sont pas vérifiés.
- La migration lie l'entrée au compteur qui répond, sans le comparer à celui d'origine. Sur une installation laissée à moitié migrée dont le compteur a été remplacé entre deux tentatives, les entités déjà renommées gardent des identifiants construits sur l'ancien numéro de série, et les entités v3 de ces mesures démarrent sans historique.
- Si vous lisez le compteur par le script RFC 2217 du dossier [serialserver](./serialserver) sur une autre machine, copiez le nouveau script sur cette machine et redémarrez son service : la v3 ne peut pas lire le compteur à travers l'ancien.
- Les titres des entrées ne sont pas migrés : un titre de la v2 reste le chemin tel qu'il a été saisi.
- Un appareil enregistré par les versions v2.0.0-beta1 à v2.0.5, identifié par l'identifiant de l'entrée, est laissé en place : la v3 rattache les entités à un appareil identifié par le matricule du compteur.
- Quand deux entrées existent pour un même compteur, la plus ancienne ou la seconde n'est pas garantie et doit être supprimée. C'est le cas quand le compteur est ajouté de nouveau avec la v3 alors qu'une ancienne entrée attend sa migration, ou quand il a été ajouté deux fois avec la v2 par deux chemins (par exemple `/dev/ttyUSB0` et son alias `by-id`), ou encore pour deux compteurs dont les numéros de série ne diffèrent que par la casse ou la ponctuation (aucun vrai compteur n'en envoie).
- Une entrée dont le mode TIC mémorisé ne correspond plus au compteur n'est jamais migrée : Home Assistant réessaie indéfiniment. Elle ne se corrige qu'en la supprimant puis en ajoutant de nouveau le compteur, ce qui démarre un nouvel historique.
- Une installation dont le port mémorisé est une URL que seul pyserial connaît (`spy://`, `hwgrep://`, `alt://`…) n'est jamais migrée : Home Assistant réessaie indéfiniment. Ajoutez de nouveau le compteur avec un chemin de périphérique.
- Les entités que vous aviez supprimées avant la mise à jour réapparaissent : la migration ne voit pas les entrées supprimées.
- Un arrêt brutal entre la sauvegarde de l'entrée et celle du registre, peu après une migration, peut faire perdre le lien avec l'historique (Home Assistant sauvegarde le registre jusqu'à environ 3 minutes après l'entrée).
- Avec deux formulaires ouverts en même temps pour un même compteur, le second se termine par une erreur. Il n'y a jamais deux entrées.
- Ajouter un compteur dont l'entrée est chargée sur le même port série affiche `cannot_connect` et non `already_configured`, tant que l'intégration garde le port ouvert, ce qui est presque toujours le cas : le port est verrouillé, et le numéro de série ne peut pas être lu. Pendant une coupure, tant que l'intégration ne tient pas le port (pendant l'attente avant la première tentative, puis entre deux tentatives pour le rouvrir, voir « Liaison perdue ou silencieuse »), le formulaire affiche `already_configured`, `cannot_read` quand le compteur ne dit rien, ou `cannot_connect` quand le port ne s'ouvre pas. Un port réseau n'est jamais verrouillé par l'intégration.

### Entités

- `EASF10` n'est pas exposé : c'est la seule étiquette des tables de la spécification que la v3 n'expose pas.
- Les noms des entités sont traduits : dans un Home Assistant en anglais, ils sont en anglais, là où la v2 les écrivait en français. Les identifiants d'entité (`entity_id`) sont conservés.
- Le comportement avec des compteurs d'avant Linky (mode historique) n'est pas vérifié. Par exemple, `IMAX` est une constante sur un Linky (90 A, ou 60 A par phase) mais un vrai maximum sur les anciens compteurs, et leur spécification donne `PMAX` en W là où la v3 garde des VA.
- Les installations de la v2.0.x en mode standard avaient un appareil identifié par `("linkytic", None)` : la v3 crée pour elles un nouvel appareil.
- `PEJP` affiche la valeur du compteur sous forme de texte (« 30 »), sans l'unité que la spécification du mode historique donne, qui est la minute.

### Lecture du TIC

- Sur une liaison bruitée, une trame qui contient un groupe d'information invalide est écartée en entier : les valeurs affichées peuvent avoir une ou plusieurs trames de retard, et beaucoup sur une liaison très bruitée. L'indicateur de qualité de liaison compte les groupes et non les trames : avec un groupe invalide dans chaque trame, aucune trame n'est enregistrée alors qu'il affiche encore environ 85 à 97 %, pendant 30 secondes au plus : il devient ensuite indisponible, comme les autres entités.
- Un délai dépassé à l'ouverture d'un port réseau est la même erreur que l'absence de numéro de série lu : le formulaire l'affiche comme `cannot_read`.
- Un numéro de série corrompu d'une façon que la somme de contrôle ne détecte pas est pris pour celui d'un autre compteur : un avertissement sur le câblage de la liaison TIC est écrit dans les logs.
- Avec la bibliothèque C de Debian (Home Assistant Core dans un environnement Python sous Debian, Ubuntu ou Raspberry Pi OS), un port dont le pilote ne sait pas faire 7 bits de données avec parité paire (7E1) ne se rouvre pas après sa première ouverture depuis que le périphérique est apparu (au démarrage du système, ou quand le périphérique a été branché), avec `OSError: [Errno 22] Invalid argument`. Les ports qui ne savent pas faire 7E1 comprennent, par exemple, l'UART mini du Raspberry Pi, les CP2101 et les UART SBSA. Les ports qui gardent 7E1, comme FTDI, CP2102 et suivants, CH341, PL2303, CDC-ACM et PL011, ne sont pas concernés, et Home Assistant OS, Supervised et Container (qui utilisent musl) non plus : utilisez un port capable de 7E1. L'échec de la réouverture a été mesuré sur des PTY Linux, pas sur de vrais ports. Les listes de pilotes ci-dessus viennent du code source du noyau Linux et ne sont pas vérifiées sur de vrais ports.
- Une entrée dont le compteur change de mode TIC ne lit plus son compteur (voir « Mode TIC du compteur »).

### Reconnexion

- L'intégration ne rouvre que le chemin configuré : un adaptateur USB qui revient sous un autre chemin de périphérique n'est pas retrouvé. Un chemin `/dev/serial/by-id/` reste le même après un débranchement. Non vérifié sur du matériel réel.
- Sur une liaison bruitée où la plupart des trames sont écartées, la surveillance de 30 secondes peut couper la liaison : le port est fermé puis rouvert, et l'historique montre alors des trous. La fréquence de ces coupures sur une liaison réelle n'est pas vérifiée.
- Avec la bibliothèque C de Debian et un port dont le pilote ne sait pas faire 7 bits de données avec parité paire (voir « Lecture du TIC »), chaque nouvelle ouverture du port échoue tant que le périphérique reste branché, y compris les réouvertures que l'intégration fait d'elle-même après 30 secondes sans trame valide (voir « Liaison perdue ou silencieuse ») : la liaison reste coupée. La liaison revient quand le périphérique est débranché puis rebranché, ou quand le système redémarre. Un port intégré à la carte, comme l'UART mini du Raspberry Pi ou un UART SBSA, ne peut pas être débranché, et un redémarrage du système le rétablit. Ces deux affirmations viennent de la lecture du code des pilotes de Linux et ne sont pas vérifiées sur du matériel. Le blocage des ouvertures et le retour de la liaison ont été mesurés sur des PTY Linux, pas sur un adaptateur qui ne sait pas faire 7E1.

### Si vous avez utilisé une préversion de la v3 (beta, rc0)

- Sur certaines installations, certaines entités démarrent sans historique.
- Sur certaines installations laissées à moitié migrées par rc0, ou dont le compteur a été remplacé entre deux betas, l'historique de `SINSTS`, `SMAXSN` et `SMAXSN-1` suit d'autres entités que la règle générale ne le donne.
- Les installations créées ou migrées par rc0 ne sont pas migrées de nouveau.
- Chaque entité dont la classe d'état est supprimée (`SMAXSN1` à `SMAXSN3`, `SMAXSN1-1` à `SMAXSN3-1` et `UMOY1` à `UMOY3`) peut faire apparaître une fois un problème de réparation dans Home Assistant, qui signale la classe d'état supprimée. Non vérifié dans un Home Assistant en marche.

## Développement

L'intégration suit les recommendation et bonnes pratiques de développement [Home Assistant](https://developers.home-assistant.io/docs/development_index/). Les tests unitaires sont réalisés avec [pytest](https://docs.pytest.org) et les analyseurs statiques avec [prek](https://prek.j178.dev). Les dépendances de développement peuvent-être installé avec pip:

```sh
pip install -r requirements_dev.txt
```

L'analyse statique (_ruff_, _mypy_, _prettier_) peut être lancé avec `prek`:

```sh
prek run --all-files
```

Il est preferrable de l'installer en crochet (_hook_) de git pour une execution automatique avant chaque commit:

```sh
prek install
```

Pour lancer les tests unitaires, utiliser `pytest`:

```sh
pytest tests
```

À savoir sur les tests :

- La CI utilise Python 3.14 (`.github/workflows/tests.yaml`).
- `tests/test_serial_reader.py` lance `socat` : il doit être dans le `PATH`. La suite s'exécute sous Linux (la CI) et sous macOS.
- La version minimale de Home Assistant (le champ `homeassistant` de `hacs.json`), la version épinglée dans `requirements_dev.txt` et celle de la phrase « Version minimale de Home Assistant » de ce fichier évoluent ensemble, et des tests le vérifient (`tests/test_supported_home_assistant.py` et `tests/test_readme.py`).
- `pytest.ini` charge en premier le plugin de test de Home Assistant, par `addopts` (`-p pytest_homeassistant`). Ne surchargez pas `addopts` : selon l'ordre dans lequel pytest charge les plugins installés, la collecte des tests peut s'arrêter sur une erreur d'import de `httpx`.
- Durée de la suite complète, mesurée à la rédaction de ce fichier : environ 130 secondes en local (macOS, Apple silicon), et entre 4 et 6 minutes en CI, sans l'installation des dépendances.

Pour les tests fonctionnels (avec Home Assistant), le plus simple est de lancer Home Assitant Core dans un terminal et l'émulateur TIC dans un autre. Pour lancer Home Assistant (génère le dossier config dans `.config`):

```sh
# Terminal 1
python -m homeassistant -c .config
# Terminal 2
python ./script/tic_emulator.py hist --tty /tmp/ttyHIST -s 012345678910 --threephase
```

L'interface HA est ensuite disponible sur [localhost:8123](http://localhost:8123).

### Architecture

![Schéma d'architecture du module](./res/linkytic_archi.excalidraw.png "Schéma d'architecture du module")

**NOTE:** l'architecture a été fortement modifée pour utiliser la boucle d'évenement `asyncio` à la place d'un thread.

### Référence

Le document de référence du protocole TIC dévelopé par Enedis est [archivé dans ce repo](./res/Enedis-NOI-CPT_54E.pdf). Vous y trouverez toutes les informations nécessaire au dévelopement ainsi que des détails sur les informations remontées par ce plugin. Celui-ci et tout autre document de référence d'implémentation pouvant se trouver dans ce répertoire ne sont évidement pas couvert par la license MIT de ce repo et reste la propriété de leurs auteurs respectifs.
