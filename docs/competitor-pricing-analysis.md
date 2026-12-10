# Positionnement tarifaire - hébergement managé et expertise

Le produit est libre et auto-hébergeable sans limite d'utilisateurs. On ne vend
donc pas une licence, on vend deux choses :

1. **De l'hébergement managé** pour ceux qui ne veulent pas opérer l'instance ;
2. **De l'expertise** pour les déploiements de plusieurs milliers d'utilisateurs.

La tarification de l'hébergement se fait **à la ressource** (vCPU / RAM /
stockage), le nombre d'utilisateurs n'étant qu'un ordre de grandeur indicatif.

Valeurs HT, converties à 1 USD ≈ 0,92 EUR. Relevé du 30 août 2026.

## 1. Ce que ça change par rapport à un modèle de licence

Vendre une licence, c'est vendre un droit d'usage : la marge est proche de 100 %
et le prix est arbitraire. Vendre de l'hébergement, c'est revendre du matériel
avec du service par-dessus : **le prix a un plancher** (le coût infra) et
**le concurrent n'est plus Nextcloud, ce sont les hébergeurs Nextcloud**.

Ces deux marchés n'ont pas les mêmes prix :

| | Éditeurs de licence | Hébergeurs managés |
|---|---|---|
| Référence | Nextcloud Enterprise 68-195 €/user/an | Hetzner Storage Share 5 €/mois, 1 To, users illimités |
| Ce qui est facturé | Le siège | La ressource ou le forfait |
| Plancher de prix | Aucun | Coût du serveur + du stockage |

## 2. Le marché de l'hébergement managé

| Offre | Prix | Modèle |
|---|---|---|
| **Hetzner Storage Share** (Nextcloud managé) | **≈ 5 €/mois** (NX11, 1 To) · 14,19 € (NX21) | Par palier de stockage, **utilisateurs illimités** |
| IONOS Nextcloud | 6 £ (≤ 5 users) · 9 £ (≤ 10) · 20 £ (≤ 25) · 45 £ (≤ 50) | Forfait par tranche d'utilisateurs |
| o2switch Cloud | 22,32 €/an, Nextcloud 250 Go inclus | Forfait, adossé à l'hébergement web |
| LRob (FR) | dès **360 €/an**, utilisateurs illimités, sauvegardes incluses | Forfait par instance |
| Le Coq Numérique (FR) | Kit déploiement 199 € · Cloud managé **69 €/mois** · dédié sur devis | Forfait par instance |
| ASC2SI (FR) | Infogérance Nextcloud dès **280 €/mois** | Contrat de service |
| Cloudeezy (FR) | Infrastructure dédiée par client, support 24/7 | Sur devis |
| PikaPods | dès **1,80 $/mois**, ajustable au CPU/RAM/stockage | **À la ressource** |
| Elestio | ≈ **17 $/mois par app** | À l'instance, fully managed |
| Ghost(Pro) | 15 $ · 29 $ · 199 $/mois, palier au nombre de membres | Forfait à la métrique d'usage |

**Le point dur : Hetzner Storage Share à 5 €/mois pour 1 To et des utilisateurs
illimités.** On ne bat pas ce prix, et il ne faut pas essayer. On le contourne :
Storage Share, c'est du stockage de fichiers ; Workspace, c'est fichiers + mail
+ agenda + chat + projets + coffre-fort, opéré par celui qui écrit le code.

Le repère haut est tout aussi utile : **ASC2SI facture 280 €/mois** pour de
l'infogérance Nextcloud, et une PME de 30 personnes paie 6 000 à 9 000 €/an chez
un intégrateur français, contre ~13 000 € chez Google Workspace. La fourchette
crédible du managé français va donc de 69 à 280 €/mois pour une PME.

## 3. Coût de revient de l'infrastructure

Gamme VPS OVHcloud 2027, tarifs « à partir de » HT relevés sur la page
publique. Trafic illimité et sauvegarde automatisée à un jour incluses partout.

| Offre | vCores | RAM | Disque NVMe | Bande passante | Prix HT/mois | € par Go de RAM |
|---|---|---|---|---|---|---|
| VPS-1 | 2 | 4 Go | 40 Go | 500 Mbit/s | **3,81 €** | 0,95 € |
| VPS-2 | 4 | 8 Go | 75 Go | 1 Gbit/s | **7,21 €** | 0,90 € |
| VPS-3 | 6 | 12 Go | 100 Go | 2 Gbit/s | **10,40 €** | 0,87 € |
| VPS-4 | 8 | 24 Go | 200 Go | 3 Gbit/s | **19,96 €** | 0,83 € |

Disques additionnels pour VPS, gamme 2027 (« espace de stockage externe »,
triple réplication annoncée). Tarifs HT relevés sur la page publique ; ils
remplacent des relevés antérieurs deux fois et demie plus chers, qui portaient
sur une gamme précédente et ne doivent plus servir de référence.

| Taille | Prix HT/mois | Ramené au To |
|---|---|---|
| 50 Go | 2,15 € | 43,00 €/To |
| 100 Go | 4,31 € | 43,10 €/To |
| 200 Go | 8,60 € | 43,00 €/To |
| 500 Go | 21,54 € | 43,08 €/To |
| 1 To | 43,10 € | 43,10 €/To |
| 5 To | 215,50 € | 43,10 €/To |
| 10 To | 431,00 € | 43,10 €/To |
| **Stockage objet S3, classe Standard** | ≈ 7 €/To | **7 €/To**, sortie gratuite |
| Kubernetes managé | control plane **gratuit** | dès ~18 €/mois |

Trois lectures :

- **Le bloc coûte environ six fois l'objet.** 43,10 € contre 7 €/To. C'est
  moins brutal que ce que laissaient croire des relevés antérieurs plus chers,
  mais c'est le chiffre qui commande la grille du §5.
- **Le tarif est parfaitement linéaire, de 50 Go à 10 To. Aucune remise de
  volume.** Le coût de stockage croît exactement comme la capacité vendue, pour
  toujours. C'est la seule ligne du modèle qui ne bénéficie d'aucune économie
  d'échelle - le coût par tenant du CPU, de la RAM et du support, lui, baisse
  quand le compte grossit.
- **Ce qu'on paie, c'est la triple réplication**, et elle a une valeur réelle :
  c'est la garantie de durabilité qu'il faudrait sinon construire soi-même. Un
  Garage auto-hébergé en réplication 3 sur du dédié bon marché revient autour de
  14 €/To, soit trois fois moins - plus l'exploitation, les disques à remplacer
  et la responsabilité de la perte.

L'échelle complète, à durabilité comparable :

| Option | € / To / mois | Exploitation |
|---|---|---|
| Objet managé, classe Standard | **7 €** | aucune |
| Garage auto-hébergé, réplication 3 | ~14 € | la vôtre |
| Espace de stockage externe (bloc, triple réplication) | **43 €** | aucune |

La conclusion ne change pas : l'objet pour les blobs, le bloc pour le jeu de
données chaud uniquement - OS, base, cache de vignettes.

### Dimensionner : l'add-on bat la montée de gamme quand il ne faut que du disque

À 43,10 €/To linéaire, ajouter un disque coûte moins cher que passer au VPS
supérieur, dès lors que le besoin porte sur le stockage et non sur le CPU ou la
RAM :

| Besoin | Via disque additionnel | Via VPS supérieur |
|---|---|---|
| ~90 Go | VPS-1 + 50 Go = **5,96 €** (2c / 4 Go) | VPS-3 = 10,40 € (6c / 12 Go) |
| ~240 Go | VPS-1 + 200 Go = **12,41 €** (2c / 4 Go) | VPS-4 = 19,96 € (8c / 24 Go, 200 Go) |
| ~540 Go | VPS-1 + 500 Go = **25,35 €** | aucun VPS ne monte si haut |

Monter de gamme reste le bon choix quand le tenant a besoin des vCore et de la
RAM qui viennent avec - ce qui est le cas dès le palier Studio. L'add-on est
l'outil du tenant qui stocke beaucoup et calcule peu.

Trois choses à lire dans ce tableau :

- **Le prix du Go de RAM est plat** — 0,95 € sur le VPS-1, 0,83 € sur le VPS-4.
  Il n'y a pas de remise de volume : consolider plusieurs tenants sur une grosse
  machine ne fait pas gagner sur le prix unitaire, seulement sur le remplissage
  de la marge inutilisée.
- **Le disque du VPS est la ressource chère.** 40 Go pour 3,81 € revient à
  environ 95 €/To/mois si on raisonne au stockage, contre 7 €/To en objet.
  Facteur 13. C'est ce qui rend la sortie des blobs vers S3 économiquement
  décisive et pas seulement architecturalement propre.
- **Le trafic illimité supprime une ligne de coût variable.** Pour une suite dont
  l'essentiel du trafic est de l'upload et du download de fichiers, c'est un
  avantage plus important que les quelques euros d'écart sur la machine.

À noter également : **le coût de la RAM a augmenté d'environ 30 % depuis fin
2025**, et OVH a répercuté par une hausse allant jusqu'à 45 % au 1er avril 2026.
La volatilité est démontrée, pas hypothétique — d'où la clause d'indexation
recommandée au §8.

Enfin, ces prix sont des tarifs « à partir de », donc très probablement à
engagement annuel. La facturation mensuelle est plus chère chez OVH : **ne vous
engagez à l'année sur un VPS que pour un client engagé à l'année chez vous**,
sinon vous portez seul le risque de résiliation.

## 4. Modèle de dimensionnement

Ressources demandées par le déploiement Kubernetes de référence
(`docs/deployments/kubernetes/app.yaml`), hors PostgreSQL :

| Composant | CPU demandé | RAM demandée | RAM max |
|---|---|---|---|
| App (gunicorn gevent, 3 workers) | 200 m | 256 Mi | 512 Mi |
| Celery worker | 100 m | 1024 Mi | 2048 Mi |
| Celery beat | 50 m | 512 Mi | 1024 Mi |
| Redis | 50 m | 512 Mi | 1024 Mi |
| Collabora (optionnel) | 250 m | 512 Mi | 2048 Mi |

Socle ≈ **0,4 vCPU / 2,3 Go**, hors base de données et hors édition
collaborative.

### Grille de capacité indicative

Ces chiffres sont **une estimation à valider par test de charge**, pas une
mesure. Ils supposent 20 % d'utilisateurs actifs simultanés et un usage mixte
fichiers/chat/agenda.

| Ressources | Utilisateurs indicatifs | Ce qui sature en premier |
|---|---|---|
| 1 vCPU / 2 Go | 1 à 10 | RAM (socle incompressible) |
| 2 vCPU / 4 Go | ~25 | Connexions SSE + Celery |
| 4 vCPU / 8 Go | ~75 | CPU sur les vignettes et la recherche |
| 8 vCPU / 16 Go | ~200 | PostgreSQL, à externaliser à ce stade |
| 16 vCPU / 32 Go | ~500 | Passage en multi-nœuds recommandé |

Trois facteurs font exploser ces ordres de grandeur, et doivent donc être
facturés séparément :

- **L'édition collaborative** (Collabora / OnlyOffice) : chaque document ouvert
  simultanément consomme de l'ordre de 0,3 à 0,5 vCPU et 200 à 300 Mo. C'est le
  premier multiplicateur de coût.
- **La synchronisation IMAP** : le module mail fait tourner Celery en continu,
  proportionnellement au nombre de comptes et au volume de messages.
- **Les connexions SSE** : chat et notifications tiennent une connexion ouverte
  par onglet actif. Peu coûteux en gevent, mais dimensionne le nombre de
  connexions PostgreSQL et la RAM.

### SQLite ou PostgreSQL : la frontière tombe sur les paliers

**En production, Redis est obligatoire.** `CELERY_TASK_ALWAYS_EAGER` n'est
actif qu'avec `DEBUG`, et avec `DEBUG` off - le défaut de l'image Docker - web,
worker et beat refusent de démarrer sans `REDIS_URL` (`core.E001` dans
`workspace/core/checks.py`) : sans broker partagé, une tâche envoyée par le web
n'atteindrait jamais le worker.

Le socle minimal d'un tenant est donc la stack de référence de
`docs/deployments/docker-compose/` : **web, worker Celery, beat et Redis**, plus
`migrate` au démarrage, la base SQLite et les fichiers sur un même volume. Le
worker lance un enfant par CPU disponible, chacun recyclé au-delà de 512 Mio
(`CELERY_WORKER_MAX_MEMORY_PER_CHILD`) : compter **1,5 à 2 Go au pire sur un
VPS-1**, qui en a 4. Le palier Perso tient, sans marge de manœuvre pour héberger
autre chose à côté.

SQLite est configuré sérieusement dans `workspace/settings/db.py` : WAL,
`synchronous=NORMAL`, `busy_timeout=60000`, `transaction_mode=IMMEDIATE`. Sur du
NVMe local c'est excellent. Deux limites décident du palier :

- **SQLite n'a qu'un écrivain à la fois, partagé entre le web et le worker.**
  Avec `IMMEDIATE` et un busy_timeout de 60 s, la contention se manifeste en
  latence, pas en erreurs - le bon réglage, mais la dégradation est silencieuse,
  et les écritures de fond du worker (traitement des fichiers, synchro mail)
  passent dans la même file que les requêtes des utilisateurs. Chat, SSE, accusés de lecture et présence
  génèrent beaucoup de petites écritures : confortable jusqu'à ~25 utilisateurs,
  risqué au-delà.
- **SQLite sur stockage réseau est à proscrire.** Sur du bloc répliqué (Longhorn,
  Ceph RBD) chaque fsync part sur le réseau et le débit transactionnel s'effondre.
  Sur du fichier partagé (NFS, CephFS) le verrouillage est cassé et le risque est
  la corruption, pas la lenteur. C'est l'argument décisif en faveur du VPS à
  disque local pour le bas de gamme.

`workspace/core/management/commands/migrate_to_postgres.py` existe déjà : le
passage n'est donc pas une urgence à gérer mais une étape de montée de gamme
productisée.

| Palier | Base | Placement |
|---|---|---|
| Perso, Équipe | SQLite WAL, web + worker + beat + Redis | VPS dédié, NVMe local |
| Studio, Entreprise | PostgreSQL + Redis + Celery | VPS plus gros ou nœud dédié |
| Sur mesure | PostgreSQL managé | Kubernetes managé |

**Le produit expose déjà `/metrics` au format Prometheus.** C'est ce qui permet
de transformer un nombre d'utilisateurs flou en engagement mesurable - voir §7.

## 5. Grille d'hébergement proposée

Prix mensuels HT, engagement mensuel ; -15 % à l'année. Le nombre d'utilisateurs
est indicatif et **n'est jamais bloqué** : c'est la ressource qui est vendue.

Un tenant = un VPS OVHcloud dédié, dans la géolocalisation la plus proche du
client. **Les blobs vont dans le stockage objet, jamais sur un disque de VPS.**
Ce n'est pas une préférence d'architecture, c'est ce qui sépare une entreprise
rentable d'une entreprise déficitaire :

Base de calcul, la même dans les deux colonnes : la capacité **affichée** est de
30 Go par utilisateur mutualisés, le coût porte sur la consommation **réelle**
attendue, de l'ordre de 10 Go par utilisateur. C'est ce que permet le pooling -
on annonce le plafond, on paie la moyenne, exactement comme Google.

| Palier | Prix | Affiché | Réel | Servi en bloc | Marge | Servi en objet | Marge |
|---|---|---|---|---|---|---|---|
| Perso · 10 u | 12 € | 300 Go | ~100 Go | 8,12 € | 32 % | 4,51 € | **62 %** |
| Équipe · 25 u | 39 € | 750 Go | ~250 Go | 17,99 € | 54 % | 8,96 € | **77 %** |
| Studio · 75 u | 89 € | 2,25 To | ~750 Go | 42,73 € | 52 % | 15,65 € | **82 %** |
| Entreprise · 200 u | 189 € | 6 To | ~2 To | 106,16 € | 44 % | 33,96 € | **82 %** |
| Dédié · 500 u | 379 € | 15 To | ~5 To | ≈ 255 € | 33 % | ≈ 75 € | **80 %** |

Servis depuis du bloc à 43,10 €/To, les paliers restent bénéficiaires, mais la
marge tombe de 62-82 % à 32-54 %. Le backend objet, livré en novembre 2026
(§7), vaut donc 30 à 45 points de marge - pour une variable d'environnement.

| Offre | VPS | Users indicatifs | Stockage inclus | Prix/mois | Coût VPS | Coût objet | Marge |
|---|---|---|---|---|---|---|---|
| **Perso** | VPS-1 · 2c / 4 Go | 1-10 | 100 Go | **12 €** | 3,81 € | 0,70 € | **62 %** |
| **Équipe** | VPS-2 · 4c / 8 Go | ~25 | 500 Go | **39 €** | 7,21 € | 3,50 € | **73 %** |
| **Studio** | VPS-3 · 6c / 12 Go | ~75 | 1 To | **89 €** | 10,40 € | 7,00 € | **80 %** |
| **Entreprise** | VPS-4 · 8c / 24 Go | ~200 | 2 To | **189 €** | 19,96 € | 14,00 € | **82 %** |
| **Dédié** | 2× VPS-4 ou Advance | ~500 | 4 To | **379 €** | ≈ 40 à 60 € | 28,00 € | **77 à 82 %** |
| **Sur mesure** | Kubernetes managé, PostgreSQL managé | 1 000+ | sur devis | **dès 900 €** | - | - | - |

Le prix par utilisateur décroît de 1,56 € à 0,76 €/mois, ce qui place l'offre
sous Infomaniak kSuite Standard (1,90 €) et à un dixième de Google Workspace ou
Microsoft 365 (14 $).

Options, facturées à part parce que ce sont les vrais postes de coût :

| Option | Prix | Coût |
|---|---|---|
| Stockage supplémentaire | **25 €/To/mois** | ≈ 7 €/To en objet |
| Édition collaborative (Collabora) | **+29 €/mois**, 10 documents simultanés | un palier de VPS |
| Sauvegarde 30 jours vers l'objet | **+15 %** du plan | ≈ 0,10 à 0,70 €/tenant |
| Instance dédiée sans mutualisation | **+50 %** du plan | perte de densité |
| Migration des données à l'entrée | dès **490 €** | prestation ponctuelle |

### Pourquoi ces montants tiennent

- **La marge va de 62 % à 82 % et croît avec la taille du plan.** Elle ne vient
  pas d'une remise de volume - le prix du Go de RAM est plat chez OVH - mais du
  fait que le socle applicatif est fixe : un tenant de 200 personnes ne coûte pas
  vingt fois un tenant de 10.
- **Le palier Perso est un produit d'appel, pas un produit rentable.** À 62 % de
  marge, il rapporte environ 90 € brut par an. Une seule heure d'intervention
  manuelle dans l'année, au TJM du §6, coûte davantage. Il n'est vendable que si
  le cycle de vie d'un tenant est intégralement automatisé - voir §7.
- **L'argument de vente est le prix affiché** : « Studio à 89 €/mois pour 75
  personnes » se compare à « six sièges Google Workspace ».
- **La sauvegarde OVH incluse ne suffit pas.** Un jour de rétention couvre le
  fichier supprimé hier, pas une corruption découverte trois jours plus tard ni
  la suppression d'un tenant repérée en fin de mois. La sauvegarde applicative
  vers l'objet reste obligatoire, et c'est elle qu'on facture en option.

### Densité : la consolidation ne rapporte presque rien

Avec quatre processus et 1,5 à 2 Go par tenant au pire, un VPS-2 (8 Go) en loge
trois ou quatre, pas huit. Le coût par tenant descend de 3,81 € à ~2 €, la marge
du palier Perso de 62 % à ~80 % - pour une isolation perdue et un domaine de
panne partagé.

**Le 1:1 n'est donc plus seulement le choix le plus simple, c'est aussi le bon
calcul.** Si la consolidation revient un jour sur la table, un piège : le worker
dimensionne sa concurrence sur les CPU que son conteneur peut utiliser. Sans
limite CPU par conteneur, chaque tenant d'une machine partagée forkerait un
enfant par cœur de l'hôte - poser `CELERY_WORKER_CONCURRENCY` ou une limite CPU
par tenant.

## 6. Grille d'expertise

C'est là qu'est la marge sur les gros déploiements, et le marché la supporte :
le TJM DevOps médian en France est de **680 €**, un senior se situe entre 800 et
950 €, un architecte entre 1 000 et 1 300 €. Un éditeur qui intervient sur son
propre code n'est pas un prestataire DevOps générique - il se place **en haut de
la fourchette**.

| Prestation | Prix | Note |
|---|---|---|
| Journée d'expertise | **950 €/jour** | Base de facturation de tout le reste |
| Audit d'architecture et cadrage | **2 900 €** (3 j) | Livrable : dimensionnement et plan de déploiement |
| Déploiement clé en main on-premise ou K8s | **6 500 à 12 000 €** | 5 à 10 jours selon l'intégration SSO/LDAP |
| Migration depuis Nextcloud, Google ou M365 | dès **4 500 €** | Données, comptes, partages |
| Développement spécifique / module métier | au TJM | Reste dans le tronc commun si générique |

Contrats de support annuels - c'est le récurrent qui compte :

| Niveau | Engagement | Prix/an |
|---|---|---|
| **Bronze** | Réponse 3 j ouvrés, mises à jour testées et annoncées | **3 900 €** |
| **Silver** | Réponse 1 j ouvré, correctifs prioritaires, 2 interventions incluses | **9 900 €** |
| **Gold** | SLA 4 h ouvrées, astreinte, influence sur la feuille de route | **24 900 €** |

**Le calcul qui emporte un compte de 2 000 personnes :** Gold à 24 900 €/an, soit
**12,45 €/user/an**, contre un minimum de 135 000 €/an chez Nextcloud Standard à
la même échelle - licence à laquelle il faut encore ajouter l'hébergement. Le
repère bas reste ASC2SI à 280 €/mois (3 360 €/an), qui borne l'entrée de gamme
du support français : Bronze doit rester dans cet ordre de grandeur.

## 7. Le point opérationnel à ne pas rater

Vendre de la ressource sans plafonner les utilisateurs crée un risque unique :
**le client met 400 personnes sur un plan à 2 vCPU, puis reproche la lenteur.**
Sans garde-fou, la conversation devient un procès en qualité de service.

La réponse est déjà dans le produit : `/metrics` expose Prometheus. Il faut donc
vendre, non pas un nombre d'utilisateurs, mais **un engagement de performance
mesuré** :

- Chaque palier porte un engagement du type « p95 sous 500 ms sur les vues
  principales ».
- La supervision détecte le dépassement et **déclenche une proposition de
  montée de gamme argumentée par les métriques du client lui-même**.
- L'upsell devient factuel et non commercial : ce n'est pas le vendeur qui
  décide que le client est trop gros, c'est son instance.

C'est un différenciateur réel face aux forfaits par tranche d'utilisateurs
(IONOS) comme face aux forfaits de stockage (Hetzner) : les deux facturent une
métrique qui n'a aucun rapport avec la performance ressentie.

### Le cycle de vie d'un tenant doit coûter zéro minute

À 62 % de marge, le palier Perso rapporte environ 90 € brut par an. Au TJM du
§6, **une heure d'intervention manuelle sur un client dans l'année coûte plus
que ce que ce client rapporte.** Ce n'est pas la marge qui contraint le bas de
gamme, c'est le temps humain.

Six automatismes conditionnent donc l'ouverture du palier à 12 €, et ils sont à
construire avant le premier client payant, pas après le vingtième :

1. **Provisioning** par Terraform et cloud-init, sans jamais ouvrir une session SSH.
2. **Mises à jour** par pull d'image sur minuterie, avec `unattended-upgrades` en
   dessous. Le VPS est jetable, il ne se répare pas à la main.
3. **Sauvegarde** continue de la base : Litestream réplique le WAL SQLite vers le
   stockage objet avec un RPO de quelques secondes, là où un dump nocturne en
   laisse 24 h. Rétention 30 jours.
4. **Métriques** poussées vers un Prometheus central : le pull ne passera pas sur
   deux cents adresses.
5. **Restauration** complète depuis zéro, sous forme d'un script déjà exécuté au
   moins une fois pour de vrai.
6. **Un stock de VPS prêts.** Commander un VPS prend de quelques minutes à
   quelques heures selon le stock du datacenter ; un client qui s'inscrit veut
   son instance tout de suite. Le stock reste générique - OS durci, Docker, image
   tirée, supervision installée, aucun secret ni domaine ni donnée - et
   l'attribution injecte les secrets, `ALLOWED_HOSTS` et le DNS, lance `migrate`
   et crée le compte admin ; un certificat wildcard rend le TLS immédiat. Règles :
   - taille ≈ inscriptions par jour × délai de réapprovisionnement, plus une
     marge - deux ou trois VPS-1 au démarrage, ~11 €/mois ;
   - facturation mensuelle sans engagement pour le stock : une machine engagée
     un an qui ne trouve pas preneur coûte l'année ;
   - le stock reçoit les mêmes mises à jour que la production, l'attribution
     tire toujours la dernière image, et une machine qui attend trop est
     recyclée plutôt que rafraîchie ;
   - ne stocker que des VPS-1, et monter de modèle à l'attribution si OVH le
     permet sans recréer la machine (à vérifier sur la gamme 2027) ;
   - un stock par région vendue, une seule région au départ.

   Le stock sert aussi de **machines de secours** - un VPS client mort est
   remplacé depuis le stock puis restauré, sans attendre une commande - et
   d'**essais**, qui ne retournent jamais au stock : une machine qui a porté des
   données client est détruite.

Si les six ne sont pas vrais, ne vendez pas le palier à 12 € : commencez à 39 €,
où une intervention manuelle reste payable.

### Le stockage des fichiers : livré, et à séparer de la base

Le backend objet est livré (#547, fermée le 21 novembre 2026). `STORAGE_BACKEND`
vaut `local` (`MEDIA_ROOT`, le défaut) ou `s3`, compatible avec tout stockage S3 -
objet managé, Garage, SeaweedFS, Ceph. Les clés reproduisent `MEDIA_ROOT` à
l'identique (`files/users/alice/Documents/report.pdf`) : le bucket se lit et se
synchronise seul, et la donnée ne dépend pas de la base pour avoir un sens. Le
choix entre bloc et objet est donc une variable d'environnement, par tenant.

**Sur un VPS, la base ne va jamais sur le disque additionnel.** Ce disque est du
bloc réseau répliqué trois fois : chaque fsync y part sur le réseau. Le
découpage :

| Donnée | Emplacement | Pourquoi |
|---|---|---|
| Base SQLite (+ `-wal`, `-shm`) | NVMe local | fsync à chaque transaction, écrivain unique |
| Redis (`appendonly`) | NVMe local | même profil d'écriture |
| `MEDIA_ROOT` | disque additionnel, ou objet | gros fichiers séquentiels, durabilité |

`DATABASE_URL` et `MEDIA_ROOT` sont indépendants : le compose de référence les met
tous deux sous `/app/data`, il suffit de deux volumes -
`DATABASE_URL=sqlite:////app/db/db.sqlite3` sur le NVMe, `MEDIA_ROOT=/app/data`
sur le disque additionnel. Laisser `FILE_UPLOAD_TEMP_DIR` à son défaut, qui vit
sous `MEDIA_ROOT` : le backend local y finalise un upload par un renommage, qui
n'est atomique que sur le même système de fichiers.

Deux pièges :

- **Monter le disque avant de démarrer les conteneurs.** Sinon l'application
  écrit dans le point de montage vide, sur le disque système, sans erreur - et
  les fichiers disparaissent derrière le montage au redémarrage suivant.
- **Vérifier si la sauvegarde 24 h du VPS couvre le disque additionnel.** Rien ne
  le garantit.

Le découpage a un effet heureux sur la durabilité : les fichiers sont sur du
stockage répliqué trois fois, la base sur un NVMe local qui ne l'est pas. La
partie fragile est donc la base, et c'est exactement celle que Litestream
protège.

## 8. Points de vigilance

- **Ne jamais brider la Community Edition.** C'est la prémisse du modèle, et
  c'est aussi ce que font Nextcloud CE, Seafile CE et Carbonio CE. Le jour où
  l'édition libre devient inutilisable, l'audience qui alimente le canal
  disparaît.
- **Ne pas indexer le prix sur le seul stockage.** Il est bon marché (3 à 6 €/To)
  et c'est le CPU/RAM qui coûte. Un client « peu de fichiers, beaucoup de mail »
  paierait trop peu ; un client « beaucoup d'archives froides » paierait trop.
- **L'égress et la sauvegarde ne sont pas dans le prix du stockage.** Hetzner
  inclut 1 To de trafic puis facture 1,20 €/To ; une restauration complète de
  4 To pour un client mécontent se chiffre.
- **La RAM se tend (+30 % depuis fin 2025).** Prévoir une clause d'indexation
  annuelle sur les contrats pluriannuels, sinon la marge est mangée en silence.
- **Le support est le vrai coût.** À 39 €/mois, deux tickets par an consomment la
  marge annuelle du plan. Les délais affichés doivent être tenables en solo :
  3 jours ouvrés sur les petits plans n'est pas une faiblesse commerciale, c'est
  la condition de survie du modèle.
- **Séparer l'hébergement de l'expertise dans le discours.** Un client qui
  achète du 89 €/mois et un client qui achète 12 000 € de déploiement n'ont ni
  le même cycle de vente ni le même interlocuteur. Deux pages, deux tarifs.

## Sources

- Hetzner Storage Share : https://io.bikegremlin.com/40172/hetzner-storage-share-managed-nextcloud/ · https://www.whtop.com/plans/hetzner.com/128274
- Hetzner stockage : https://www.hetzner.com/storage/object-storage/ · https://hostbrr.com/storagebox-vs-hetzner-vs-s3.html
- IONOS Nextcloud : https://www.ionos.co.uk/digitalguide/server/tools/nextcloud-hosts/
- Hébergeurs Nextcloud français : https://www.lecoqnumerique.fr/services/cloud-souverain-collaboratif/tarifs · https://www.lrob.fr/en/web-hosting/nextcloud-private-cloud/ · https://www.asc2si.fr/prestations/independance-open-source · https://cloudeezy.com/hebergement-nextcloud.html
- PikaPods / Elestio : https://www.pikapods.com/ · https://dev.to/vikasprogrammer/i-compared-6-platforms-for-deploying-self-hosted-apps-in-2026-3j8
- Ghost(Pro) : https://thatmarketingbuddy.com/pricing/ghost
- Coûts VPS : https://getdeploying.com/hetzner-vs-ovh · https://abdulkadersafi.com/blog/vps-prices-are-rising-everywhere-in-2026-hetzner-ovhcloud-hostinger
- TJM France : https://www.lafabriquedunet.fr/agences/pages/agences-devops/tarifs · https://travail-industrie.com/simulateur-tjm/developpement-it/devops-sre/expert · https://liora.io/tjm-devops
- Nextcloud Enterprise (repère haut) : https://www.trustradius.com/products/nextcloud/pricing
- Infomaniak kSuite : https://www.infomaniak.com/en/support/faq/80/discover-ksuite-and-its-products
- Microsoft 365 / Google Workspace : https://redriver.com/collaboration/microsoft-365-price-increase-2026 · https://workspace.google.com/pricing
