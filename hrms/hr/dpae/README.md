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
| Swagger « DPAE v1.0.0 » | authentification XML avec `siret`, `nom`, `prenom`, `motdepasse`, `service`, `Content-Type: application/xml` ; jeton ensuite porté par `Authorization: DPAELogin jeton=...` ; bornes des identifiants (`siret` 14, `nom` 1–64, `prenom` 1–39, `motdepasse` 8–30) ; dépôt unitaire (un salarié par flux) ; ressources de retours `lister-retours-declarant`, `lister-retours-flux`, `telecharger-retour` ; dates de chemin `yyyyMMddHHmmss` (14 chiffres, 24 h) ; `idFlux` 1–50 caractères, `idRetour` 1–10 |
| `NAT/5491` | règles de déclaration : NIR de 13 ou 15 caractères avec les cas `2A`/`2B` et cohérence sexe/année/mois avec l'identité déclarée, département de naissance obligatoire, types de contrat **`1` = CDD, `2` = CDI, `3` = CTT**, date d'embauche à ±1 an de la déclaration (une date passée dans cette fenêtre est admise), service de santé référencé ou `MT01`/`MT999`, obligatoire sauf CTT ; **bornes de champs** : téléphone facultatif mais 10 chiffres s'il est renseigné, code postal à 5 chiffres différent de `00000`, nom/prénom/commune de naissance/adresse et commune employeur de 32 caractères maximum, code URSSAF de 1 à 3 chiffres, code NAF/APE de 4 ou 5 caractères, et `end_date` qui ne peut pas précéder `start_date` |
| INSEE, `https://xml.insee.fr/schema/nir.html` | clé du NIR : `clé = 97 − (NIR modulo 97)`, avec `2A` lu `19` et `2B` lu `18` avant le modulo |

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
| types `1=CDD` `2=CDI` `3=CTT`, fenêtre ±1 an, `MT01`/`MT999`, bornes de champs (téléphone, code postal, longueurs, ordre des dates) | **recoupé sur cette URL officielle** : `NAT/5491`, `https://cedito-medias.urssaf.fr/medias/PortailAPI/files/documentationAPIs/DPAE/5491-API-DPAE-Fonctionnement-2021.pdf` |
| clé NIR `97 − (NIR modulo 97)` et substitution `2A→19`, `2B→18` | **recoupée** sur la fiche publique INSEE |

Les points marqués « non relus » restent donc « à confirmer » avec le compte
abonné avant tout dépôt réel, comme indiqué plus bas et dans le code.

## Contenu

| Module | Rôle |
| --- | --- |
| `constants.py` | URLs, ressources, codes service, indicateurs test/réel, namespaces, bornes Swagger, constantes `NAT/5491` et INSEE — définies une seule fois |
| `models.py` | `Employer`, `Employee`, `Contract`, `EmployeeGroup`, `DpaeDues` : porteurs de données, valeurs fournies telles quelles |
| `validation.py` | `validate_dues()` et `compute_nir_key()` : liste des `ValidationIssue` (champ + message), règles `NAT/5491` et clé INSEE incluses |
| `xml_builder.py` | `build_dpae_xml()` : document `ISO-8859-1`, mode test par défaut ; `read_test_indicator()` : lecture fail-closed de l'indicateur d'un flux existant |
| `config.py` | `DpaeConfig` : identifiants bornés, quatre URLs et ressources configurables, port concentrateur, racine d'authentification configurable, borne de taille des réponses |
| `client.py` | `DpaeClient` : `authenticate()`, `deposit()`, `list_returns_by_declarant()`, `list_returns_by_flux()`, `download_return()` — sans redirection suivie, réponses gzip décodées sous borne et trames tronquées refusées |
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

Deux garde-fous HTTP sont toujours actifs :

- **aucune redirection n'est suivie** — un `301`, `302`, `303`, `307` ou `308`
  est conservé comme `DpaeHttpError` (statut et corps), donc un `307` sur un
  dépôt ne peut pas rejouer le flux vers la cible du `Location` ;
- **une réponse gzip est décompressée sous borne** (`max_response_bytes`, 8 Mio
  par défaut) : le corps reçu puis son contenu gonflé sont bornés, une bombe zip
  lève `DpaeResponseError` au lieu d'être matérialisée en mémoire ;
- **une réponse gzip tronquée est refusée** : `zlib` ne lève pas d'exception sur
  une trame coupée, il rend les octets qu'il a pu gonfler. Le client exige donc
  `decompressor.eof` après `flush()` et lève `DpaeResponseError` sinon — une
  coupure de 1, 5 ou 10 octets ne renvoie jamais un document partiel.

Chaque requête annonce `Accept-Encoding: gzip` : `urllib` ajoute sinon
`Accept-Encoding: identity`, ce qui interdirait les réponses gzip documentées par
le guide `NAT/5492`. L'en-tête est posé dans le transport, donc présent sur
l'authentification, le dépôt et les trois `GET`.

## Utilisation

Les valeurs ci-dessous sont fictives et reprennent l'exemple public `NAT/5492`.
La date de déclaration et les dates de contrat sont calculées pour rester dans
la fenêtre `NAT/5491` de ±1 an : le bloc s'exécute tel quel, sans identifiant et
sans réseau.

```python
import datetime

from hrms.hr.dpae import (
	Contract,
	DpaeDues,
	Employee,
	EmployeeGroup,
	Employer,
	build_dpae_xml,
	validate_dues,
)

declared_on = datetime.date.today()
start_date = declared_on + datetime.timedelta(days=1)
end_date = start_date + datetime.timedelta(days=60)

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
				nir="1700175000000",  # NIR fictif, ou les 15 caractères avec la clé
				nir_key="40",  # clé INSEE de ce NIR fictif
				birth_date="1970-01-01",
				birth_town="PARIS",
				birth_department_code="75",  # obligatoire, cohérent avec le NIR
			),
			contract=Contract(
				start_date=start_date.isoformat(),
				start_time="12:30:00",
				contract_type="2",  # 1 CDD, 2 CDI, 3 CTT
				nature_code="CDI",  # valeur de FR_Contract.Nature.Code
				health_service_code="387",  # sauf CTT
				end_date=end_date.isoformat(),
			),
		)
	],
)

issues = validate_dues(dues, declared_on=declared_on)  # [] : flux complet
payload = build_dpae_xml(dues, declared_on=declared_on)  # mode test, indicateur 1

assert issues == [], issues
assert b"<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>" in payload
```

Le bloc suivant n'est **pas** exécuté par la suite de tests : il atteint le
service de production (en mode test) et exige les identifiants du compte abonné,
fournis par un canal secret — jamais un littéral dans un fichier versionné.

```python
import os

from hrms.hr.dpae import DpaeClient, DpaeConfig

config = DpaeConfig(
	siret=os.environ["DPAE_SIRET"],  # 14 chiffres
	nom=os.environ["DPAE_NOM"],  # 1–64 caractères
	prenom=os.environ["DPAE_PRENOM"],  # 1–39 caractères
	motdepasse=os.environ["DPAE_MOTDEPASSE"],  # 8–30 caractères
	service=os.environ.get("DPAE_SERVICE", "25"),  # 25 déclarant, 98 concentrateur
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

Troisième verrou, structurel : l'indicateur d'un flux est **lu**, pas cherché
comme une sous-chaîne. `read_test_indicator()` — utilisé par `deposit()` et
exposé par `payload_is_real_mode()` — impose quatre conditions, toutes avant le
moindre appel réseau :

1. la racine du document est `FR_DUE_Upload` ; un document enraciné ailleurs
   (`<F>`, `<Flux>`, l'indicateur seul en racine) est refusé ;
2. l'indicateur est un **enfant direct** de cette racine : un
   `FR_DUE_Upload.Test.Indicator` imbriqué est refusé, même si l'enfant direct
   dit `1` ;
3. il y en a exactement un ;
4. sa valeur vaut `1` ou `120`, espaces internes et de bord retirés (un
   `1 20` se lit donc `120` et reste refusé en l'absence d'opt-in).

Un flux malformé, sans indicateur, imbriqué, multiple ou de valeur inconnue est
donc refusé au lieu d'être supposé « test ».

## Configuration

`DpaeConfig` valide ses champs à la construction (`DpaeConfigError`).

| Champ | Défaut | Rôle |
| --- | --- | --- |
| `siret` | — | SIRET **14 chiffres** du compte abonné (ou du concentrateur) |
| `nom` | — | identité de l'abonné, **1–64 caractères** |
| `prenom` | — | identité de l'abonné, **1–39 caractères** |
| `motdepasse` | — | mot de passe du compte abonné, **8–30 caractères** ; exclu de `repr()` |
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
| `concentrator_port` | `None` | port appliqué au dépôt, à la consultation et au téléchargement — **jamais** à l'authentification. `None` vaut « `8443` si `service=98`, aucun port sinon » ; une valeur explicite (`443`, `8443`, …) remplace ce défaut |
| `timeout` | `30.0` | délai HTTP en secondes |
| `max_response_bytes` | `8388608` (8 Mio) | borne du corps reçu **et** de son contenu gonflé après gzip ; une trame gzip tronquée est refusée |
| `allow_real_deposit` | `False` | autorise un dépôt portant l'indicateur `120` |

Les bornes d'identifiants sont celles du Swagger : un `nom` de 65 caractères, un
`prenom` de 40 ou un `motdepasse` de 7 est refusé **localement**, avant tout
appel, avec un message qui nomme le champ et la borne.

Les trois ressources de retours sont paramétrées par chemin : elles ne doivent ni
commencer sans `/` ni finir par `/` (un paramètre est ajouté ensuite), et cette
contrainte est vérifiée à la construction.

## Établissement — chemin de production

Le compte abonné n'est pas lu dans l'environnement en production : il est porté
par le DocType `Etablissement`, un SIRET par établissement (14 chiffres, unique),
avec `nom`, `prenom`, `service` (`25` ou `98`) et le mot de passe dans un champ
`Password` en `permlevel: 1`. Frappe le chiffre dans `__Auth`, le remplace par un
placeholder dans la ligne et ne l'affiche ni en liste, ni en filtre, ni à
l'export ; seul System Manager peut l'écrire ou le lire.

Côté serveur, `hrms.hr.doctype.dpae.dpae.load_config_from_etablissement(name)` —
HR Manager ou System Manager, **non whitelistée** — construit le `DpaeConfig` avec
`doc.get_password("motdepasse")` et ne renvoie jamais le secret : il reste dans
l'objet, dont `repr()` l'exclut. `load_config_from_environment()` reste le chemin
des tests hors ligne et n'est pas le chemin de production.

## Validation locale

`validate_dues(dues, *, declared_on=None, enforce_hire_window=True,
allow_multiple_employees=False)` couvre l'exemple officiel et les règles
`NAT/5491`. Chaque rejet porte le chemin du champ (`employer.siret`,
`employee_groups[0].employee.nir`, …).

| Champ | Règle |
| --- | --- |
| `employer.siret` | présent, 14 chiffres |
| `employer.ape_code` | présent, **4 ou 5 caractères** — la largeur seule est sourcée, aucune regex plus restrictive (majuscule, chiffres) n'est inventée |
| `employer.urssaf_code` | présent, **1 à 3 chiffres** |
| `employer.street_designation`, `employer.town` | présents, **32 caractères maximum** |
| `employer.postal_code` | présent, **5 chiffres** et **différent de `00000`** |
| `employer.phone_number` | facultatif ; **exactement 10 chiffres** s'il est renseigné |
| `employee.surname`, `employee.christian_name` | présents, sans espace de bord, **32 caractères maximum** |
| `employee.sex_code` | `1` ou `2` |
| `employee.nir` | présent, **13 caractères ou 15** avec la clé ; structure INSEE : sexe (1/2), année, mois, **lieu de naissance (5 caractères)**, ordre (3) — département sur deux chiffres puis commune sur trois en métropole, `2A`/`2B` pour la Corse, **département sur trois chiffres puis commune sur deux dans les DOM** (`971`), `99` puis code pays à l'étranger ; **le sexe, l'année et le mois doivent concorder avec `sex_code` et `birth_date`**, le mois doit être 01–12, et le **département du NIR doit désigner exactement le même département que `birth_department_code`** |
| `employee.nir_key` | requise si le NIR fait 13 caractères ; **recalculée selon INSEE** et comparée à la valeur fournie (voir ci-dessous) |
| `employee.birth_date` | date `YYYY-MM-DD` réelle |
| `employee.birth_town` | présent, **32 caractères maximum** |
| `employee.birth_department_code` | **obligatoire** ; `75`, `2A`, `971` ; comparé **exactement** au département du NIR (un NIR `971` ne vaut pas `97`) ; seule exception, la Corse historique `20` ↔ `2A`/`2B`, symétrique |
| `contract.start_date` | date `YYYY-MM-DD` réelle, dans la fenêtre **±1 an** autour de `declared_on` |
| `contract.start_time` | `HH:MM` ou `HH:MM:SS`, valeurs dans les bornes |
| `contract.contract_type` | **`1` (CDD), `2` (CDI) ou `3` (CTT)** |
| `contract.nature_code` | présent, sans espace (valeur de `FR_Contract.Nature.Code`) |
| `contract.health_service_code` | présent : code référencé (chiffres) ou `MT01`/`MT999` ; **facultatif pour un CTT (`contract_type = 3`)** |
| `contract.end_date` | facultatif ; date `YYYY-MM-DD` si fournie, et **postérieure ou égale à `start_date`** dès que les deux dates sont valides |
| `employee_groups` | **un seul salarié par flux** par défaut (dépôt unitaire) |

### Clé NIR (INSEE)

`compute_nir_key(base13)` applique la règle publiée par l'INSEE :
`clé = 97 − (NIR modulo 97)`, en lisant `2A` comme `19` et `2B` comme `18` avant
le modulo. Exemples : `1700175000000 → 40`, `170012A001001 → 66`,
`270012B001001 → 43`, `1700197150000 → 87` (département `971`, commune `50`).

La validation **recalcule** toujours la clé au lieu de faire confiance à la
valeur fournie : une clé arbitraire `00`, `01`, `98` ou `99` est refusée dès
qu'elle diffère de la clé calculée. Le résultat de la règle est toujours dans
`01..97` — `00` et `98`/`99` sont donc structurellement impossibles et ne peuvent
être que des valeurs erronées.

Le département est lu selon la structure INSEE puis comparé **exactement** à
`birth_department_code` :

- en métropole, deux chiffres de département puis trois de commune (`75` ↔ `75`) ;
- en Corse, `2A`/`2B` désignent la même lettre, et le code historique `20`
  (recodage d'avant 1976) est toléré **symétriquement** : `20` en face de
  `2A`/`2B`, et `2A`/`2B` en face de `20`. En revanche `2A` et `2B` restent deux
  départements distincts et ne se valent jamais ;
- dans les DOM, **trois chiffres de département puis deux de commune** : la forme
  valide pour un département déclaré `971` est `1700197150000` (département
  `971`, commune `50`, ordre `000`), pas `1700197500000`, qui se lit département
  `975` ; comparer `971` au préfixe `97` serait faux ;
- à l'étranger, `99` puis trois chiffres de pays, comparés au code `99`.

Cette clé prouve que le numéro est *interne* ; elle ne prouve **pas** que le NIR
est attribué à la personne déclarée.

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
- les redirections ne sont pas suivies et les réponses gzip sont gonflées sous
  borne : ni rejeu silencieux d'un flux, ni bombe zip ;
- aucun identifiant réel, aucun NIR réel et aucun jeton ne figure dans ce dépôt :
  les fixtures reprennent les valeurs fictives de l'exemple public
  (`99999999999999`) et des mots de passe manifestement faux. Le NIR de la
  fixture est fictif et cohérent (`1700175000000`, clé INSEE `40`, pour un homme
  né le 1970-01-01 dans le 75) : le placeholder `1000000000000` de l'exemple
  public, dont le mois de naissance `00` contredit sa propre date, ne satisfait
  plus les contrôles `NAT/5491`.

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

`test_readme_example.py` extrait le bloc `python` de la section « Utilisation »
et l'exécute tel quel (les imports `hrms.hr.dpae` étant résolus vers le paquet
chargé) : l'exemple du README est donc vérifié, pas seulement écrit.

`test_red_controls.py` verrouille les défauts corrigés : chaque contrôle y échoue
sur le livrable visé et passe sur la version courante. Il se rejoue sur un ancien
paquet avec `DPAE_PACKAGE_DIR=<paquet extrait>` ; le module de support y retire
les champs et mots-clés que cette version n'avait pas, pour que le contrôle
échoue sur le comportement et non sur un symbole manquant. Défauts verrouillés :
types de contrat inversés (`1` CDI / `2` CDD), fenêtre de 8 jours refusant toute
date passée, dates de consultation `YYYY-MM-DD`, identifiants non bornés, charset
restrictif au lieu du percent-encodage, racine d'authentification
`Authentication`, NIR sans cohérence sexe/année/mois, `MT01`/`MT999` refusés,
indicateur réel invisible derrière un namespace, XML malformé ou ambigu envoyé
au lieu d'être refusé, **clé NIR acceptée sans recalcul**, **racine de flux non
contrôlée et indicateur imbriqué ou multiple toléré**, **port `8443` absent pour
un concentrateur**, **identifiants hors bornes Swagger acceptés**, **redirection
suivie sur un dépôt**, **réponse gzip non décodée et non bornée**, **département
DOM comparé au préfixe `97` au lieu du département à trois chiffres**,
**`Accept-Encoding: identity` imposé par `urllib`**, **limites `NAT/5491` non
sourcées dans la documentation**, **téléphone non contrôlé, code postal `00000`
accepté, textes non bornés à 32 caractères, NAF/APE figé sur « 4 chiffres + une
majuscule », code URSSAF figé sur trois chiffres, `end_date` antérieure à
`start_date` acceptée**, **tolérance corse `20` → `2A`/`2B` à sens unique**,
**trame gzip tronquée rendue comme document partiel**.

Ces contrôles se rejouent contre la livraison précédente (`6b95daeb`) : les
contrôles ajoutés pour ce delta y échouent, et passent sur la version courante.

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
7. **Champs `NAT/5491` non représentables dans le XML fourni.** Seuls les champs
   dont le caractère obligatoire est sourcé sont listés — aucune balise publiée
   n'existe pour eux, le générateur n'en écrit aucune et ne les invente pas.
   `NAT5491_FIELDS_WITHOUT_XML_ELEMENT` porte exactement :
   - la **raison sociale de l'employeur**, obligatoire pour `NAT/5491` et absente
     de l'exemple `FR_DUE_Upload` (contrat amendé, critère 5) ;
   - le **code du type de contrat `NAT/5491`** (`1` = CDD, `2` = CDI, `3` = CTT) :
     la validation l'exige, le XML ne porte que `FR_Contract.Nature.Code`, dont le
     vocabulaire reste à confirmer (limite 4).

   **Conséquence : un dépôt réel exige un flux brut complet, contrôlé et validé
   par un humain** — le mode `real` du socle ne suffit pas à lui seul à couvrir
   ces champs.
8. **Aucun dépôt réel effectué.** Le socle n'a jamais été exécuté contre
   `urssaf.fr` : la validation de bout en bout en mode test reste à faire avec un
   compte abonné, et le mode réel reste subordonné au point 7.

## Procédure de validation avec identifiants

1. Renseigner `DpaeConfig` depuis un canal secret (variables d'environnement lues
   par l'appelant, jamais un littéral ni un message) : SIRET 14 chiffres, `nom` et
   `prenom` exacts de « Mon profil > gérer mes coordonnées » (bornes Swagger),
   mot de passe du compte abonné (8–30 caractères), `service` `25` ou `98`.
2. Confirmer avec l'Urssaf la racine XML d'authentification et, si le compte est
   concentrateur, l'application du port `8443` (`service="98"` l'applique par
   défaut au dépôt, à la consultation et au téléchargement ; `concentrator_port`
   permet de le remplacer — SIRET du concentrateur à l'authentification, SIRET
   employeur dans le flux).
3. Construire le flux avec `build_dpae_xml(dues)` — indicateur `1`, mode test — et
   vérifier `validate_dues(dues) == []` avec la vraie date de déclaration.
4. `client.authenticate()`, puis `client.deposit(payload)` ; une réponse `3xx`
   doit être traitée comme une erreur, jamais comme un succès.
5. Suivre les retours avec `client.list_returns_by_declarant(...)` ou
   `client.list_returns_by_flux(...)`, télécharger avec
   `client.download_return(...)` ; la consultation couvre 13 mois, le
   téléchargement 3 mois.
6. Un dépôt réel (`mode="real"` **et** `allow_real_deposit=True`) exige un accord
   humain explicite, un vrai embauché, un flux brut complet couvrant les champs du
   point 7 des limites, et la revue des retours AEE/AR/BAN/CCO/BIS avant toute
   mise en production.
