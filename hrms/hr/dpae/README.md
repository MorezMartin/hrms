# dpae — socle DPAE (XML + client HTTP)

Socle Python autonome pour construire un flux DPAE au format XML `FR_DUE_Upload`
et l'échanger avec l'API URSSAF. Ce paquet est la première vague du chantier
DPAE : il ne contient **aucun** DocType, aucune écriture métier et aucun accès à
une base Frappe.

## Sources

| Référence | Usage ici |
| --- | --- |
| Guide `NAT/5492`, octobre 2021, « L'API DPAE — Guide d'implémentation » | `POST /deposer-dsn/1.0/`, corps gzip, `Content-Type: text/plain`, table d'adressage des services, exemple officiel `FR_DUE_Upload`, rétention des retours (13 mois en consultation, 3 mois au téléchargement), port `8443` des concentrateurs |
| FAQ `NAT/5493`, « API DPAE » | `service=25` (déclarant direct ou tiers déclarant), `service=98` (concentrateur) ; indicateur de test `1` en XML, `120` en réel ; `C_VERSION=TST` en TXT ; pas de sandbox DPAE distincte — le test se fait sur le service de production en mode test |
| Swagger « DPAE v1.0.0 » | authentification XML avec `siret`, `nom`, `prenom`, `motdepasse`, `service`, `Content-Type: application/xml` ; jeton ensuite porté par `Authorization: DPAELogin jeton=...` ; dépôt unitaire (un salarié par flux) ; ressources de retours `lister-retours-declarant`, `lister-retours-flux`, `telecharger-retour` ; dates de chemin `yyyyMMddHHmmss` (14 chiffres, 24 h) ; `idFlux` 1–50 caractères, `idRetour` 1–10 |
| `NAT/5491` | règles de déclaration : NIR de 13 ou 15 caractères avec les cas `2A`/`2B` et cohérence sexe/année/mois avec l'identité déclarée, département de naissance obligatoire, types de contrat **`1` = CDD, `2` = CDI, `3` = CTT**, date d'embauche à ±1 an de la déclaration (une date passée dans cette fenêtre est admise), service de santé référencé ou `MT01`/`MT999`, obligatoire sauf CTT |

**État de vérification des sources.** Les hôtes `*.urssaf.fr` sont injoignables
depuis l'atelier de forge : la connexion TCP vers `depot.dpae-edi.urssaf.fr:443`
et vers `portailapi.urssaf.fr` n'aboutit pas. Ce qui a pu être recoupé, et ce qui
ne l'a pas été :

| Élément | État |
| --- | --- |
| `service=25` (déclarant/tiers déclarant), `service=98` (concentrateur) | **recoupé** dans la FAQ `NAT/5493` |
| indicateur de test `1` en XML, `120` en réel, sur le service de production (pas de sandbox) | **recoupé** dans la FAQ `NAT/5493` |
| `https://mon.urssaf.fr/authentifier_dpae`, `/deposer-dsn/1.0/`, `/lister-retours-flux/1.0/{idFlux}`, `/telecharger-retour/1.0/{idFlux}/{idRetour}` | **recoupés** dans la FAQ `NAT/5493` et la table d'adressage `NAT/5492` |
| `/lister-retours-declarant/1.0/…`, format de date `yyyyMMddHHmmss`, longueurs d'identifiants, `Content-Type: application/xml`, racine `identifiants`, jeton `DPAELogin jeton=…` | **non relus** : Swagger `DPAE v1.0.0` inaccessible — repris du contrat de gate |
| types `1=CDD` `2=CDI` `3=CTT`, fenêtre ±1 an, `MT01`/`MT999`, cohérence du NIR | **non relus** : `NAT/5491` inaccessible et absent de la FAQ — repris du contrat de gate |

Les points de la dernière ligne restent donc « à confirmer » avec le compte
abonné avant tout dépôt réel, comme indiqué plus bas et dans le code.

## Contenu

| Module | Rôle |
| --- | --- |
| `constants.py` | URLs, ressources, codes service, indicateurs test/réel, namespaces, constantes `NAT/5491` — définies une seule fois |
| `models.py` | `Employer`, `Employee`, `Contract`, `EmployeeGroup`, `DpaeDues` : porteurs de données, valeurs fournies telles quelles |
| `validation.py` | `validate_dues()` : liste des `ValidationIssue` (champ + message), règles `NAT/5491` incluses |
| `xml_builder.py` | `build_dpae_xml()` : document `ISO-8859-1`, mode test par défaut |
| `config.py` | `DpaeConfig` : identifiants, quatre URLs et ressources configurables, port concentrateur optionnel, racine d'authentification configurable |
| `client.py` | `DpaeClient` : `authenticate()`, `deposit()`, `list_returns_by_declarant()`, `list_returns_by_flux()`, `download_return()` |
| `tests/` | suite hors ligne, serveur HTTP loopback réel, contrôles rouges |

Aucun module n'importe `frappe` et aucun appel réseau n'a lieu à l'import ni à la
construction d'un `DpaeClient`.

## Services appelés

| Service | Méthode | Ressource |
| --- | --- | --- |
| Authentification | `POST` | `https://mon.urssaf.fr/authentifier_dpae`, `Content-Type: application/xml` |
| Dépôt | `POST` | `https://depot.dpae-edi.urssaf.fr/deposer-dsn/1.0/`, corps gzip, `Content-Type: text/plain`, `Content-Encoding: gzip` |
| Retours — déclarant | `GET` | `/lister-retours-declarant/1.0/{dateDebut}[/{dateFin}]` |
| Retours — flux | `GET` | `/lister-retours-flux/1.0/{idFlux}` |
| Retours — téléchargement | `GET` | `/telecharger-retour/1.0/{idFlux}/{idRetour}` |

Les trois services de retours sont des **GET sans corps**, avec paramètres de
chemin. Les dates suivent le format Swagger `yyyyMMddHHmmss` (14 chiffres,
horloge 24 h) — un `YYYY-MM-DD` est refusé. Les identifiants sont bornés aux
longueurs Swagger (`idFlux` 1–50, `idRetour` 1–10) puis **percent-encodés** sans
charset restrictif : `FLUX 2026/01` devient `FLUX%202026%2F01` et reste un seul
segment. Seuls les jetons de traversée `.` et `..` sont refusés, l'encodage ne
pouvant pas les neutraliser. Toute valeur inutilisable lève `DpaeRequestError`
**avant** la construction de l'URL, donc avant tout appel réseau. Après
authentification, chaque appel porte `Authorization: DPAELogin jeton=...`.

## Utilisation

```python
from hrms.hr.dpae import Contract, DpaeClient, DpaeConfig, DpaeDues, Employee, EmployeeGroup, Employer
from hrms.hr.dpae import build_dpae_xml, validate_dues

dues = DpaeDues(
	employer=Employer(
		siret="99999999999999",
		ape_code="8110Z",
		urssaf_code="257",
		street_designation="44 rue DES TEST",
		town="CAEN",
		postal_code="14000",
		phone_number="0000000000",
	),
	employee_groups=[
		EmployeeGroup(
			employee=Employee(
				surname="TEST",
				christian_name="Alain",
				sex_code="1",
				nir="1700175000000",  # ou les 15 caractères avec la clé
				nir_key="99",
				birth_date="1970-01-01",
				birth_town="PARIS",
				birth_department_code="75",  # obligatoire
			),
			contract=Contract(
				start_date="2015-07-17",
				start_time="12:30:00",
				contract_type="2",  # 1 CDD, 2 CDI, 3 CTT
				nature_code="CDI",  # valeur de FR_Contract.Nature.Code
				health_service_code="387",  # sauf CTT
				end_date="2015-09-15",
			),
		)
	],
)

issues = validate_dues(dues, declared_on="2015-07-10")  # [] si le flux est complet
payload = build_dpae_xml(dues, declared_on="2015-07-10")  # mode test, indicateur 1

config = DpaeConfig(
	siret="99999999999999",
	nom="FICTIF",
	prenom="Camille",
	motdepasse="…",  # fourni par le canal secret, jamais en clair ici
	service="25",  # 25 déclarant direct, 98 concentrateur
)
client = DpaeClient(config)
client.authenticate()  # jeton gardé en mémoire seulement
client.deposit(payload)  # POST gzip -> /deposer-dsn/1.0/
client.list_returns_by_declarant("20260105123000", "20260205123000")
client.list_returns_by_flux("FLUX-1")
client.download_return("FLUX-1", "RET-1")
```

## Mode test et mode réel

| `mode` | `FR_DUE_Upload.Test.Indicator` | Usage |
| --- | --- | --- |
| `"test"` (défaut) | `1` | dépôt de test sur le service de production |
| `"real"` | `120` | dépôt réel, après validation humaine |

`build_dpae_xml(dues)` sans argument produit toujours `1`. La valeur `120` exige
la chaîne exacte `"real"` : `"120"`, `"REAL"`, `" real"`, `True`, `1`, `None` et
les autres formes sont refusées par `DpaeConfigError`. Aucun paramètre ne permet
de passer un indicateur directement.

Deuxième verrou, côté transport : `DpaeClient.deposit()` refuse tout flux portant
l'indicateur `120` tant que `DpaeConfig.allow_real_deposit` n'est pas explicitement
`True`, et il refuse sans rien envoyer.

## Configuration

`DpaeConfig` valide ses champs à la construction (`DpaeConfigError`).

| Champ | Défaut | Rôle |
| --- | --- | --- |
| `siret` | — | SIRET 14 chiffres du compte abonné (ou du concentrateur) |
| `nom`, `prenom` | — | identité de l'abonné, telle qu'inscrite dans « Mon profil » |
| `motdepasse` | — | mot de passe du compte abonné ; exclu de `repr()` |
| `service` | `"25"` | `25` déclarant direct / tiers déclarant, `98` concentrateur |
| `auth_url` | `https://mon.urssaf.fr/authentifier_dpae` | URL complète d'authentification |
| `deposit_url` | `https://depot.dpae-edi.urssaf.fr` | base du dépôt |
| `consult_url` | `https://consultation.dpae-edi.urssaf.fr` | base des consultations |
| `download_url` | `https://telechargement.dpae-edi.urssaf.fr` | base du téléchargement |
| `deposit_path` | `/deposer-dsn/1.0/` | ressource de dépôt |
| `list_declarant_path` | `/lister-retours-declarant/1.0` | ressource de consultation par déclarant |
| `list_flux_path` | `/lister-retours-flux/1.0` | ressource de consultation par flux |
| `download_path` | `/telecharger-retour/1.0` | ressource de téléchargement |
| `auth_root_element` | `identifiants` | racine XML de l'authentification — **hypothèse à confirmer** avec le compte abonné ; `Authentication` n'est délibérément pas conservé |
| `concentrator_port` | `None` | port `8443` pour un concentrateur, appliqué au dépôt et aux retours — jamais à l'authentification |
| `timeout` | `30.0` | délai HTTP en secondes |
| `allow_real_deposit` | `False` | autorise un dépôt portant l'indicateur `120` |

Les trois ressources de retours sont paramétrées par chemin : elles ne doivent ni
commencer sans `/` ni finir par `/` (un paramètre est ajouté ensuite), et cette
contrainte est vérifiée à la construction.

## Validation locale

`validate_dues(dues, *, declared_on=None, enforce_hire_window=True,
allow_multiple_employees=False)` couvre l'exemple officiel et les règles
`NAT/5491`. Chaque rejet porte le chemin du champ (`employer.siret`,
`employee_groups[0].employee.nir`, …).

| Champ | Règle |
| --- | --- |
| `employer.siret` | présent, 14 chiffres |
| `employer.ape_code` | présent, 4 chiffres puis une lettre majuscule |
| `employer.urssaf_code` | présent, 3 chiffres |
| `employer.street_designation`, `employer.town` | présents |
| `employer.postal_code` | présent, 5 chiffres |
| `employer.phone_number` | facultatif, encodable en `ISO-8859-1` |
| `employee.surname`, `employee.christian_name` | présents, sans espace de bord |
| `employee.sex_code` | `1` ou `2` |
| `employee.nir` | présent, **13 caractères ou 15** avec la clé ; structure : sexe (1/2), année, mois, département (dont 2A/2B), commune, ordre ; **le sexe, l'année et le mois doivent concorder avec `sex_code` et `birth_date`**, et le mois doit être 01–12 |
| `employee.nir_key` | requise si le NIR fait 13 caractères ; pour un NIR de 15, la clé est dans la valeur et une clé fournie doit concorder |
| `employee.birth_date` | date `YYYY-MM-DD` réelle |
| `employee.birth_town` | présent |
| `employee.birth_department_code` | **obligatoire** ; `75`, `2A`, `971` |
| `contract.start_date` | date `YYYY-MM-DD` réelle, dans la fenêtre **±1 an** autour de `declared_on` |
| `contract.start_time` | `HH:MM` ou `HH:MM:SS`, valeurs dans les bornes |
| `contract.contract_type` | **`1` (CDD), `2` (CDI) ou `3` (CTT)** |
| `contract.nature_code` | présent, sans espace (valeur de `FR_Contract.Nature.Code`) |
| `contract.health_service_code` | présent : code référencé (chiffres) ou `MT01`/`MT999` ; **facultatif pour un CTT (`contract_type = 3`)** |
| `contract.end_date` | facultatif ; date `YYYY-MM-DD` si fournie |
| `employee_groups` | **un seul salarié par flux** par défaut (dépôt unitaire) |

La **fenêtre d'embauche** (`HIRE_WINDOW_YEARS = 1`) exige que la date de début
tombe entre un an avant et un an après la date de déclaration, **bornes
incluses**. Une date d'embauche passée dans cette fenêtre est légitime : la règle
DSN des 8 jours ne s'applique pas à la DPAE et n'est pas importée ici.
`declared_on` accepte une `date` ou une chaîne `YYYY-MM-DD` ; il vaut
`date.today()` par défaut et reste injectable pour rejouer un dossier passé de
façon déterministe. `enforce_hire_window=False` est une décision explicite de
l'appelant, jamais un repli silencieux. La multi-embauche
(`allow_multiple_employees=True`) n'est admise qu'une fois validée
contractuellement.

Toutes les valeurs texte doivent être encodables en `ISO-8859-1`, sinon le champ
est rejeté. Une valeur absente n'est jamais remplacée : l'élément correspondant
est omis du document, et un champ obligatoire absent fait échouer
`build_dpae_xml()` avec `DpaeValidationError`. Un NIR de 15 caractères est scindé
en base de 13 et clé de 2 pour remplir les deux éléments documentés — c'est une
décomposition de la valeur fournie, pas une fabrication.

## Sécurité

- le mot de passe et le jeton ne sont jamais journalisés, ni retournés par une
  méthode, ni présents dans un `repr()` ; les lignes de log ne portent que
  l'opération, l'URL, le statut et la taille du corps ;
- `DpaeConfig.__repr__` masque `motdepasse` ;
- les réponses XML et les erreurs HTTP sont conservées telles quelles
  (`DpaeResponse`, `DpaeHttpError.status` / `.body`) sans être recopiées en log ;
- aucun identifiant réel, aucun NIR réel et aucun jeton ne figure dans ce dépôt :
  les fixtures reprennent les valeurs fictives de l'exemple public
  (`99999999999999`) et des mots de passe manifestement faux. Le NIR de la
  fixture est fictif et cohérent (`1700175000000`, clé `99`, pour un homme né le
  1970-01-01) : le placeholder `1000000000000` de l'exemple public, dont le mois
  de naissance `00` contredit sa propre date, ne satisfait plus les contrôles de
  cohérence `NAT/5491`.

## Tests

```bash
# depuis la racine du dépôt
python3 -m unittest discover -s hrms/hr/dpae/tests -p 'test_*.py'
```

Les tests n'utilisent ni mock du client ni réseau externe : un vrai
`ThreadingHTTPServer` est démarré sur `127.0.0.1` et reçoit de vraies requêtes
(méthode, chemin, en-têtes, corps gzip décompressé, corps vide des GET).
`test_network_isolation.py` installe pour toute la durée de la suite un garde qui
refuse toute connexion ou résolution DNS hors loopback, et vérifie dans un
sous-processus que l'import du paquet ne déclenche aucun appel réseau. Le paquet
est chargé par chemin de fichier — sans importer `hrms`, dont l'`__init__`
requiert Frappe — ce qui prouve l'absence de dépendance à Frappe.

`test_red_controls.py` verrouille les défauts corrigés : chaque contrôle y échoue
sur le livrable précédent (`ab674a5`) et passe sur la version courante — types de
contrat inversés (`1` CDI / `2` CDD), fenêtre de 8 jours refusant toute date
passée, dates de consultation `YYYY-MM-DD`, identifiants non bornés, charset
restrictif au lieu du percent-encodage, racine d'authentification
`Authentication`, NIR sans cohérence sexe/année/mois, `MT01`/`MT999` refusés,
indicateur réel invisible derrière un namespace et XML malformé ou ambigu envoyé
au lieu d'être refusé. Il se rejoue sur l'ancien livrable avec
`DPAE_PACKAGE_DIR=<paquet extrait>`.

## Limites et points à confirmer

1. **Pas de validation XSD.** Le XSD DPAE ne fait pas partie de la documentation
   disponible : le socle reproduit la structure de l'exemple officiel et garantit
   un XML parsable, sans prétendre être valide au sens du schéma.
2. **Format TXT non implémenté.** Le format à plat (990 caractères) n'est pas
   livré ; seul le XML l'est. `C_VERSION=TST` en TXT n'est donc pas géré.
3. **Racine d'authentification — à confirmer.** Le guide `NAT/5492` ne montre pas
   le corps d'authentification et le Swagger n'a pas pu être lu. `identifiants`
   est l'hypothèse de travail reprise du contrat, modifiable via
   `auth_root_element` ; c'est le premier point à confirmer avec le compte abonné.
4. **Vocabulaire de `FR_Contract.Nature.Code` — à confirmer.** Seul l'exemple
   officiel publie une valeur (`CDI`). `nature_code` est donc fourni par
   l'appelant et rendu tel quel ; le type `NAT/5491` (`1`/`2`/`3`) est un champ
   distinct, utilisé par la validation et **non rendu** dans le XML, faute de
   vocabulaire publié.
5. **Fenêtre d'embauche — à confirmer.** La fenêtre `±1 an` autour de
   `declared_on` vient de `NAT/5491` tel que relayé par le contrat ; le document
   `NAT/5491` n'a pas pu être relu depuis l'atelier.
6. **Multi-embauche désactivée.** Le Swagger décrit un dépôt unitaire ; le socle
   refuse plus d'un salarié par flux tant que la multi-embauche n'est pas validée.
7. **Aucun dépôt réel effectué.** Le socle n'a jamais été exécuté contre
   `urssaf.fr` : la validation de bout en bout en mode test reste à faire avec un
   compte abonné.

## Procédure de validation avec identifiants

1. Renseigner `DpaeConfig` depuis un canal secret (variables d'environnement lues
   par l'appelant, jamais un littéral ni un message) : SIRET 14 chiffres, `nom` et
   `prenom` exacts de « Mon profil > gérer mes coordonnées », mot de passe du
   compte abonné, `service` `25` ou `98`.
2. Confirmer avec l'Urssaf la racine XML d'authentification et, si le compte est
   concentrateur, le port `8443` (`service="98"`, `concentrator_port=8443`, SIRET
   du concentrateur à l'authentification et SIRET employeur dans le flux).
3. Construire le flux avec `build_dpae_xml(dues)` — indicateur `1`, mode test — et
   vérifier `validate_dues(dues) == []` avec la vraie date de déclaration.
4. `client.authenticate()`, puis `client.deposit(payload)`.
5. Suivre les retours avec `client.list_returns_by_declarant(...)` ou
   `client.list_returns_by_flux(...)`, télécharger avec
   `client.download_return(...)` ; la consultation couvre 13 mois, le
   téléchargement 3 mois.
6. Un dépôt réel (`mode="real"` **et** `allow_real_deposit=True`) exige un accord
   humain explicite, un vrai embauché et la revue des retours AEE/AR/BAN/CCO/BIS
   avant toute mise en production.
