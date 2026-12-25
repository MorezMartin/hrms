# dpae — socle DPAE (XML + client HTTP)

Socle Python autonome pour construire un flux DPAE au format XML `FR_DUE_Upload`
et le transmettre à l'API URSSAF. Ce paquet est la première vague du chantier
DPAE : il ne contient **aucun** DocType, aucune écriture métier et aucun accès à
une base Frappe.

## Sources

| Référence | Usage ici |
| --- | --- |
| Guide `NAT/5492`, octobre 2021, « L'API DPAE — Guide d'implémentation » | `POST /deposer-dsn/1.0/`, corps gzip, `Content-Type: text/plain`, table d'adressage des services, exemple officiel `FR_DUE_Upload`, rétention des retours (13 mois en consultation, 3 mois au téléchargement) |
| FAQ `NAT/5493`, « API DPAE » | `service=25` (déclarant direct ou tiers déclarant), `service=98` (concentrateur) ; indicateur de test `1` en XML, `120` en réel ; `C_VERSION=TST` en TXT ; pas de sandbox DPAE distincte — le test se fait sur le service de production en mode test |
| Swagger « DPAE v1.0.0 » | authentification XML avec `siret`, `nom`, `prenom`, `motdepasse`, `service` ; jeton ensuite porté par `Authorization: DPAELogin jeton=...` |
| Guide `DSN_Guide-implementation-API` (référence [2] du guide DPAE) | noms de ressources des retours, identiques en DSN et en DPAE (`/consulter-retours-dsn`, `/telecharger-retour-dsn`) |

**Limite de vérification.** Les hôtes `*.urssaf.fr` sont injoignables depuis
l'atelier de forge : la connexion TCP vers `depot.dpae-edi.urssaf.fr:443` et vers
`portailapi.urssaf.fr` n'aboutit pas. La FAQ `NAT/5493` et le Swagger `DPAE v1.0.0`
n'ont donc pas pu être relus pendant ce chantier ; leurs règles (codes service,
indicateurs test/réel, champs d'authentification, en-tête du jeton) sont reprises
du plan de forge, lui-même adossé à ces deux documents. Les deux enveloppes qui ne
figurent pas dans le guide `NAT/5492` sont isolées dans une seule fonction chacune
et signalées plus bas dans « Limites » : le corps d'authentification et le corps
des demandes de retours.

## Contenu

| Module | Rôle |
| --- | --- |
| `constants.py` | URLs, chemins, codes service, indicateurs test/réel, namespaces — valeurs gelées, définies une seule fois |
| `models.py` | `Employer`, `Employee`, `Contract`, `EmployeeGroup`, `DpaeDues` : porteurs de données, valeurs fournies telles quelles |
| `validation.py` | `validate_dues()` : retourne la liste des `ValidationIssue` (champ + message) |
| `xml_builder.py` | `build_dpae_xml()` : document XML `ISO-8859-1`, mode test par défaut |
| `config.py` | `DpaeConfig` : identifiants, quatre URLs configurables, port concentrateur optionnel |
| `client.py` | `DpaeClient` : `authenticate()`, `deposit()`, `consult_returns()`, `download_return()` |
| `tests/` | suite hors ligne, serveur HTTP loopback réel |

Aucun module n'importe `frappe` et aucun appel réseau n'a lieu à l'import ni à la
construction d'un `DpaeClient`.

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
				nir="1000000000000",
				nir_key="99",
				birth_date="1970-01-01",
				birth_town="PARIS",
				birth_department_code="75",
			),
			contract=Contract(
				start_date="2015-07-17",
				start_time="12:30:00",
				nature_code="CDI",
				health_service_code="387",
				end_date="2015-09-15",
			),
		)
	],
)

issues = validate_dues(dues)  # [] si le flux est complet
payload = build_dpae_xml(dues)  # mode test, indicateur 1, encodage ISO-8859-1
# payload = build_dpae_xml(dues, mode="real")  # indicateur 120, jamais par défaut

config = DpaeConfig(
	siret="99999999999999",
	nom="FICTIF",
	prenom="Camille",
	motdepasse="…",  # fourni par le canal secret, jamais en clair ici
	service="25",  # 25 déclarant direct, 98 concentrateur
)
client = DpaeClient(config)
client.authenticate()  # jeton gardé en mémoire seulement
client.deposit(payload)  # gzip -> /deposer-dsn/1.0/
client.consult_returns(request_xml)  # /consulter-retours-dsn/1.0/
client.download_return(request_xml)  # /telecharger-retour-dsn/1.0/
```

## Mode test et mode réel

Le mode est le seul axe qui sépare un dépôt de test d'un dépôt réel.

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
`True`, et il refuse alors sans rien envoyer.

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
| `consult_url` | `https://consultation.dpae-edi.urssaf.fr` | base de la consultation |
| `download_url` | `https://telechargement.dpae-edi.urssaf.fr` | base du téléchargement |
| `deposit_path` | `/deposer-dsn/1.0/` | ressource de dépôt |
| `consult_path` | `/consulter-retours-dsn/1.0/` | ressource de consultation |
| `download_path` | `/telecharger-retour-dsn/1.0/` | ressource de téléchargement |
| `concentrator_port` | `None` | port `8443` pour un concentrateur, appliqué au dépôt, à la consultation et au téléchargement — jamais à l'authentification ; inutile pour un déclarant direct |
| `timeout` | `30.0` | délai HTTP en secondes |
| `allow_real_deposit` | `False` | autorise un dépôt portant l'indicateur `120` |

Table d'adressage (guide `NAT/5492`) :

| Service | URL | Chemin |
| --- | --- | --- |
| Authentification | `https://mon.urssaf.fr/authentifier_dpae` | — |
| Dépôt | `https://depot.dpae-edi.urssaf.fr` | `/deposer-dsn/1.0/` |
| Retours — consultation | `https://consultation.dpae-edi.urssaf.fr` | `/consulter-retours-dsn/1.0/` |
| Retours — téléchargement | `https://telechargement.dpae-edi.urssaf.fr` | `/telecharger-retour-dsn/1.0/` |

Les concentrateurs précisent le port `8443` sur le dépôt, la consultation et le
téléchargement, jamais sur l'authentification.

## Validation locale

`validate_dues()` couvre les champs de l'exemple officiel. Chaque rejet porte le
chemin du champ (`employer.siret`, `employee_groups[0].employee.nir`, …).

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
| `employee.nir` | présent, 13 chiffres |
| `employee.nir_key` | présente, 2 chiffres |
| `employee.birth_date` | date `YYYY-MM-DD` |
| `employee.birth_town` | présent |
| `employee.birth_department_code` | facultatif ; `75`, `2A` ou `971` |
| `contract.start_date` | date `YYYY-MM-DD` |
| `contract.start_time` | `HH:MM` ou `HH:MM:SS`, valeurs dans les bornes |
| `contract.nature_code` | présent, sans espace |
| `contract.health_service_code` | présent, numérique |
| `contract.end_date` | facultatif ; date `YYYY-MM-DD` si fournie |

Toutes les valeurs texte doivent être encodables en `ISO-8859-1`, sinon le champ
est rejeté. Une valeur absente n'est jamais remplacée : l'élément correspondant
est simplement omis du document, et un champ obligatoire absent fait échouer
`build_dpae_xml()` avec `DpaeValidationError`.

## Sécurité

- le mot de passe et le jeton ne sont jamais journalisés, ni retournés par une
  méthode, ni présents dans un `repr()` ; les lignes de log ne portent que
  l'opération, l'URL, le statut et la taille du corps ;
- `DpaeConfig.__repr__` masque `motdepasse` ;
- les réponses XML et les erreurs HTTP sont conservées telles quelles
  (`DpaeResponse`, `DpaeHttpError.status` / `.body`) pour analyse, sans être
  recopiées dans les logs ;
- aucun identifiant réel, aucun NIR réel et aucun jeton ne figure dans ce dépôt :
  les fixtures des tests utilisent les valeurs fictives de l'exemple public
  (`99999999999999`, `1000000000000`) et des mots de passe manifestement faux.

## Tests

```bash
# depuis la racine du dépôt
python3 -m unittest discover -s hrms/hr/dpae/tests -p 'test_*.py'
```

Les tests n'utilisent ni mock du client ni réseau externe : un vrai
`ThreadingHTTPServer` est démarré sur `127.0.0.1` et reçoit de vraies requêtes
(chemin, en-têtes, corps gzip décompressé). `test_network_isolation.py` installe
en plus, pour toute la durée de la suite, un garde qui refuse toute connexion ou
résolution DNS hors loopback, et vérifie dans un sous-processus que l'import du
paquet ne déclenche aucun appel réseau. Le paquet est chargé par chemin de fichier
— sans importer `hrms`, dont l'`__init__` requiert Frappe — ce qui prouve
l'absence de dépendance à Frappe.

## Limites assumées

1. **Pas de validation XSD.** Le XSD DPAE ne fait pas partie de la documentation
   disponible : ce socle reproduit la structure de l'exemple officiel et garantit
   un XML parsable, il ne prétend pas être valide au sens du schéma.
2. **Format TXT non implémenté.** Le format à plat (990 caractères) n'est pas
   livré ; seul le XML l'est. `C_VERSION=TST` en TXT n'est donc pas géré ici.
3. **Enveloppe d'authentification non confirmée.** Le guide `NAT/5492` ne montre
   pas le corps d'authentification. `DpaeClient.build_auth_body()` produit un XML
   `<Authentication>` avec les cinq champs documentés ; c'est le point à corriger
   en premier si le Swagger confirme un autre nom d'enveloppe.
4. **Corps des demandes de retours.** Les services de consultation et de
   téléchargement sont adressés et authentifiés correctement, mais le schéma de
   leur corps de requête n'est pas documenté dans le guide : `consult_returns()`
   et `download_return()` transmettent le corps fourni par l'appelant, sans le
   construire, et sans compression. Les en-têtes et la réponse sont réels.
5. **Chemins de retours.** `/consulter-retours-dsn/1.0/` et
   `/telecharger-retour-dsn/1.0/` suivent la convention de ressource DSN rappelée
   par le guide ; ils sont configurables et n'ont pas été confrontés à un dépôt
   réel.
6. **Aucun dépôt réel effectué.** Le socle n'a jamais été exécuté contre
   `urssaf.fr` : la validation de bout en bout en mode test reste à faire avec un
   compte abonné.

## Procédure de validation avec identifiants

1. Renseigner `DpaeConfig` depuis un canal secret (variables d'environnement lues
   par l'appelant, jamais un littéral ni un message) : SIRET 14 chiffres, `nom` et
   `prenom` exacts de « Mon profil > gérer mes coordonnées », mot de passe du
   compte abonné, `service` `25` ou `98`.
2. Pour un concentrateur : `service="98"`, `concentrator_port=8443`, SIRET du
   concentrateur à l'authentification et SIRET employeur dans le flux.
3. Construire le flux avec `build_dpae_xml(dues)` — donc indicateur `1`, mode
   test — et vérifier `validate_dues(dues) == []`.
4. `client.authenticate()`, puis `client.deposit(payload)`.
5. Suivre le retour avec `client.consult_returns(...)`, télécharger avec
   `client.download_return(...)` ; la consultation couvre 13 mois, le
   téléchargement 3 mois.
6. Un dépôt en mode réel (`mode="real"` **et** `allow_real_deposit=True`) exige un
   accord humain explicite, un vrai embauché et la revue des retours AEE/AR/BAN/
   CCO/BIS avant toute mise en production.
