# DPAE Deposit Attempt — tentative persistée, idempotence

Un dépôt DPAE sort du bâtiment : une fois le flux susceptible d'être parti,
aucun état local ne peut prouver que le service ne l'a pas reçu. Cette DocType
enregistre donc **la tentative**, séparément du statut métier de la `DPAE`, et
c'est elle — pas `DPAE.status` — qui décide si un nouvel envoi est permis.

Ce paquet ne contient **aucun** appel URSSAF. Il livre le socle : la tentative
persistée, la clé stable, la machine d'état, l'unicité et le verrou, et
l'intégration *fail-closed* du lot de dépôt existant. Le transport réel et le
mode réel restent le paquet suivant.

## Ce qu'ERPNext fait réellement (lu sur cette forge)

Le pattern n'est **pas** un `exists` avant insertion. Fichiers et mécanismes
réellement lus dans l'arbre ERPNext local :

| Fichier | Mécanisme |
| --- | --- |
| `erpnext/selling/doctype/sales_order/sales_order.py` — `make_work_orders` (l. 1894-1924) | Construit un `Work Order` par ligne de commande et l'insère par `frappe.get_doc({...}).insert()`. **Aucune** clé, **aucun** test d'unicité, **aucun** verrou à cet endroit : la création est volontairement naïve. |
| `erpnext/manufacturing/doctype/work_order/work_order.py` — `validate_work_order_against_so` (l. 664-701) | C'est là qu'est la protection : somme SQL de `qty - process_loss_qty` sur les Work Orders **soumis et non `Closed`** du même `production_item` + `sales_order`, auto-exclusion par nom, puis refus `OverProductionError` si le total dépasse la quantité de la commande plus le pourcentage de surproduction (`Manufacturing Settings`). Un agrégat sur les engagements existants, jamais « une ligne existe-t-elle ». |
| `erpnext/manufacturing/doctype/production_plan/work_order_quantities.py` — `lock_plan_row` (l. 49-82) | Relit la ligne de plan avec `frappe.db.get_value(..., as_dict=True, for_update=True)` pour sérialiser les soumissions concurrentes sur cette ligne. |
| idem — `get_committed_quantities(..., for_update=True)` (l. 101-139) | Ajoute `.for_update()` à la requête pour qu'une soumission concurrente voie les quantités déjà engagées. |
| idem — `get_pending_quantities` (l. 84-99) | Quantités restantes = planifiées − engagées. |
| `erpnext/manufacturing/doctype/production_plan/production_plan.py` — `onload` (l. 124-134) | Expose le même calcul en `pending_work_order_qty`. |
| `erpnext/manufacturing/doctype/work_order/work_order.json` | **Aucun** champ `unique` : le total engagé est protégé par le verrou de ligne et l'agrégat, pas par une contrainte de base. |

Trois conséquences pour les DPAE, et c'est la raison d'être de ce module :

1. **L'agrégat n'a pas d'équivalent.** Une DPAE ne se consomme pas contre une
   quantité planifiée : le même contenu ne peut être renvoyé qu'une fois la
   réponse précédente connue. L'invariant est l'état lui-même, donc il doit être
   stocké — d'où une DocType de tentatives et une machine d'état, pas un
   compteur.
2. **Le verrou seul ne suffit pas.** Le verrou de ligne sérialise deux
   soumissions, mais une réponse perdue ne laisse aucune ligne à comparer, et un
   `exists` suivi d'un `insert` a une fenêtre entre les deux instructions. La
   contrainte d'unicité de `attempt_key` transforme cette fenêtre en insertion
   refusée ; le second appel **recharge** l'état stocké au lieu de se fier à sa
   propre lecture.
3. **Le point de commit change tout.** ERPNext commite le Work Order dans la
   même transaction que le rollup du plan. Une DPAE déjà peut-être chez le
   service ne peut pas attendre la confirmation locale : `SentUnknown` est
   commité **avant** l'appel sortant, dans sa propre transaction.

## Clé et empreinte

```
attempt_key = <nom DPAE>:<payload_hash>
payload_hash = sha256(json canonique des champs métier stables)
```

Champs métier retenus (ordre figé, `attempts.BUSINESS_FIELDS`) : les champs du
flux (`siret`, `ape_code`, `urssaf_code`, bloc employeur, identité, NIR et clé,
naissance, contrat, dates et heure de début, date de fin) plus `employee`.

Exclus volontairement : `status` et `declared_on` (le statut métier, que la
tentative ne doit pas suivre, et une date technique par défaut « aujourd'hui »),
les liens administratifs (`timesheet`, `timesheet_detail`, `sales_order`,
`company`, `etablissement` — dont les données sont déjà recopiées dans le flux)
et toutes les colonnes techniques de Frappe (`name`, `creation`, `modified`,
`owner`, `modified_by`, `docstatus`, `idx`).

Conséquences, et c'est ce que les tests fixent :

- un changement **technique** (statut, date de déclaration, rattachement à une
  autre feuille, simple réenregistrement) conserve la clé ;
- un changement **métier** produit une nouvelle empreinte et donc une nouvelle
  tentative — mais l'ancienne, si elle est `SentUnknown` ou
  `AcceptedPendingConfirmation`, doit être réconciliée avant tout nouvel envoi ;
- l'empreinte est à sens unique : aucun champ, en particulier aucun NIR, n'est
  stocké dans la tentative.

## Machine d'état

| État | Sens | Sorties autorisées |
| --- | --- | --- |
| `Prepared` | tentative ouverte, contenu empreinté, rien envoyé | `SentUnknown`, `FailedBeforeSend` |
| `SentUnknown` | **commitée avant l'appel sortant** ; toute incertitude y reste | `AcceptedPendingConfirmation`, `Rejected`, `FailedBeforeSend` (sur preuve) |
| `AcceptedPendingConfirmation` | réponse validée acceptée, référence non secrète persistée, confirmation locale pas encore faite | `Confirmed`, `Rejected` |
| `Confirmed` | déclaration `Déclaré` côté local | terminal |
| `Rejected` | refus du service | terminal, **aucun renvoi automatique** |
| `FailedBeforeSend` | preuve qu'aucun octet n'est parti | `Prepared` (seul réarmement) |

`SentUnknown` ne retourne jamais à `Prepared` : ce serait une autorisation de
renvoyer. Le seul réarmement est `FailedBeforeSend` → `Prepared`, et il exige
une preuve locale (flux non rendable, écriture d'outbox non commitée, transport
refusé avant connexion).

## Protection en écriture

Le desk **lit** une tentative et ne l'écrit jamais. La propriété est tenue par
trois verrous indépendants, parce qu'aucun ne suffit seul :

1. **Permissions.** `dpae_deposit_attempt.json` n'accorde à aucun rôle
   `create`, `write` ni `delete` — seulement `read`/`export`/`print`/`report`.
   Le formulaire et l'API REST refusent donc l'opération, quels que soient les
   rôles de l'utilisateur.
2. **Jeton privé.** `frappe.permissions.has_permission` laisse passer
   inconditionnellement l'utilisateur `Administrator`, et
   `Document.has_permission` court-circuite dès que `flags.ignore_permissions`
   est posé. Le contrôleur refuse donc toute écriture qui ne porte pas
   `attempts._ATTEMPT_WRITE` sur `flags` : une identité d'objet, jamais une
   colonne, qu'aucune requête HTTP ne peut transporter.
3. **Comparaison avec l'état stocké.** `get_doc_before_save()` — chargé par
   `check_if_latest()` **avant** `validate` — sert à refuser toute transition
   absente de `TRANSITIONS` et toute modification de `dpae`, `attempt_key` ou
   `payload_hash`. Un `SentUnknown` ne devient donc pas `Confirmed` à la main,
   et une tentative existante ne devient pas la ligne d'un autre contenu.

`on_trash` refuse la suppression sans exception : la ligne *est* la preuve de
l'envoi. Les champs `read_only` du JSON ne participent pas à cette protection —
ce sont des propriétés d'affichage, elles n'atteignent jamais l'API.

## Concurrence et unicité

- `attempt_key` porte `unique: 1` : deux tentatives pour le même contenu sont
  impossibles, et une insertion concurrente échoue au lieu de dupliquer.
- La `DPAE` est relue avec `frappe.get_doc("DPAE", name, for_update=True)` —
  la forme qu'ERPNext utilise lui-même (`Bin`, ligne de plan) — puis la
  tentative est relue par clé avec
  `frappe.db.get_value(..., as_dict=True, for_update=True)`.
- La recherche d'une tentative **non terminée** de la même déclaration
  (`find_unfinished`) est une lecture de plusieurs lignes : elle utilise
  `frappe.db.get_values(..., fieldname=[...], as_dict=True, for_update=True)`.
  `frappe.db.get_all(..., for_update=True)` serait une erreur serveur :
  `frappe.get_all` aboutit à `frappe/model/qb_query.py::DatabaseQuery.execute`,
  dont la signature n'a pas de paramètre `for_update`. Un test compare les deux
  signatures au source Frappe quand un arbre est présent, et le double refuse le
  mot-clé comme le serveur.
- Le second appel **recharge** la tentative : `Confirmed` est ignoré,
  `AcceptedPendingConfirmation` reprend la confirmation locale avec la référence
  persistée sans renvoyer le flux, `SentUnknown` répond
  `reconciliation_required`, `Rejected` ne déclenche aucun renvoi.

## Intégration au lot

`hrms.hr.doctype.dpae.bulk._deposit_one` consulte la tentative **avant** tout
transport. Sans transport ni validateur configuré, rien n'est écrit — pas même
une tentative : le refus est prononcé avant l'ouverture de la ligne. Dès qu'un
envoi est possible, l'ordre est : rendre le flux, ouvrir `Prepared`, commiter
`SentUnknown`, appeler, valider, persister `AcceptedPendingConfirmation` et la
référence, puis confirmer localement et passer `Confirmed`.

Deux points de rupture sont volontairement asymétriques :

- si la persistance de `SentUnknown` échoue, **aucun appel** n'est fait (et la
  tentative reste `Prepared`, ce qui est exact : rien n'est parti) ;
- si la persistance de `AcceptedPendingConfirmation` échoue après une réponse
  acceptée, la confirmation locale **n'est pas** faite : la déclaration reste
  `Validé`, l'état reste `SentUnknown`, et un nouvel envoi est interdit tant que
  la réconciliation n'a pas eu lieu.

La confirmation locale, sa projection de ligne, la promotion du parent et le
passage à `Confirmed` forment **un seul acte** : `_deposit_one` et
`_resume_confirmation` entrent tous deux dans le même gestionnaire de contexte
(`_Confirmation`, `with confirmation:`) qui détient
`DEPOSIT_CONFIRMATION_SAVEPOINT` autour de `confirm_declaration` **et** de
`record_confirmed`, et ne le libère qu'à la fin. Si `record_confirmed` — ou
l'écriture du DPAE, de sa ligne ou du parent — échoue, `__exit__` annule les
quatre ensemble et l'exception remonte : il ne reste jamais un DPAE `Déclaré`
avec une tentative encore `AcceptedPendingConfirmation`, état qu'aucune reprise
ne pourrait réparer (le DPAE n'étant plus `Validé`, la confirmation refuserait).

L'échec de la **libération** du savepoint est traité comme un échec de l'acte :
`close()` rappelle le rollback avant de propager l'exception. C'est ce qui
justifie le gestionnaire de contexte — un `close()` placé dans la branche `else`
d'un `try` échapperait à ses `except`, et les quatre écritures resteraient
partiellement commitées.

Le savepoint est ouvert **après** le commit de `AcceptedPendingConfirmation` :
un `COMMIT` libère les savepoints de la transaction, et un savepoint ouvert
avant lui ne restaurait plus rien — c'est cette contrainte que le double du
harnais modélise, et que le test d'échec forcé vérifie par son effet.

## Tests et contrôles rouges

`hrms/hr/doctype/dpae/tests/test_dpae_idempotence.py` fixe la clé, les six
états, l'unicité, le verrou, l'ordre « persister avant d'envoyer » et la porte du
lot (ignoré / reprise locale / réconciliation / refus non renvoyé), plus
l'absence de flux et de NIR dans la tentative et dans la réponse.

`.../test_dpae_idempotence_red_controls.py` prouve que la base
`0f43d63b…` ne satisfait pas ces tests : aucun `attempts.py` ni DocType de
tentative n'y existe, son `bulk.py` n'a aucune consultation de tentative, et le
même scénario de réponse perdue y envoie **deux** flux au lieu d'un.

`.../test_dpae_attempt_protection.py` sonde les protections de ce socle :
édition manuelle `SentUnknown` → `Confirmed` refusée (permission, jeton et
machine d'état, y compris avec `Administrator` et `ignore_permissions`),
suppression refusée, changement de `dpae`/`attempt_key`/`payload_hash` refusé,
verrou demandé à une API qui le supporte (signature comparée au source Frappe),
échec forcé de `record_confirmed` et **échec forcé de `release_savepoint`** —
sur le dépôt comme sur la reprise — sans laisser de DPAE `Déclaré` ni de parent
promu.

`.../test_dpae_scope_hygiene.py` lit le diff du paquet contre `0f43d63b…` et
refuse toute référence à un arbre hors périmètre : la racine de travail
interdite, ses voisines, le répertoire temporaire système, ou tout chemin absolu
sous la racine de données qui ne serait pas sous `workspaces/`. Les motifs sont
assemblés par fragments pour que le scan, qui se lit lui-même, ne se signale pas.

Les contrôles qui lisent le source Frappe n'utilisent que des arbres
**autorisés** : `DPAE_FRAPPE_QUERY` (chemin de `frappe/database/query.py`) et
`FRAPPE_SOURCE` (paquet `frappe` ou bench `apps/frappe`), sinon une recherche
bornée sous la racine de workspace, liens résolus et candidats extérieurs
écartés. Aucun chemin absolu n'est écrit dans le code livré, et l'absence de
checkout fait *sauter* le contrôle, jamais deviner.

## Limites — bench et Frappe

- **Aucun bench ici.** Ces suites tournent hors `bench` : la DocType et les
  contrôleurs sont rejoués par un double en mémoire
  (`hrms/hr/doctype/dpae/tests/dpae_doctype_harness.py`) qui lit les vrais
  `*.json`, applique les `reqd`, `unique`, `default`, les hooks post-écriture et
  les verrous simulés. Un `bench --site … migrate` puis
  `bench --site … run-tests --module hrms.hr.doctype.dpae.tests.test_dpae_idempotence`
  reste la validation de référence et n'a pas été exécuté.
- **Verrou simulé, pas bloquant.** Le double ne peut pas suspendre un thread :
  `for_update=True` y est enregistré et un conflit entre deux sessions
  explicites est refusé (`LockHeldError`) au lieu d'attendre. Le comportement
  certifié est celui qui compte : aucun second envoi, et relecture de l'état
  stocké. La sémantique réelle (`SELECT … FOR UPDATE`, attente puis lecture
  fraîche) n'est vérifiable que sur un bench MariaDB/InnoDB.
- **`frappe.db.commit()` au milieu d'une requête.** Le contrat impose une
  transaction distincte pour `SentUnknown`. Sur un bench, ce commit clôt la
  transaction HTTP en cours et **relâche** le verrou de ligne : la protection
  restante est la contrainte d'unicité plus la relecture de la tentative, ce que
  les tests fixent explicitement. Frappe n'aime pas ces commits intermédiaires ;
  c'est assumé, documenté, et c'est le prix de « persister avant d'envoyer ».
- **Pas d'outbox de reprise automatique.** Aucun job ne réconcilie les
  `SentUnknown` : la réconciliation est humaine (ou celle du paquet transport),
  et un `SentUnknown` bloque tout renvoi automatique.
- **Aucun schéma d'accusé de réception URSSAF** n'est supposé : ni
  `transport_reference`, ni `response_status` ne sont interprétés ici.
