# Journal des décisions

Une entrée par choix qui ne se déduit pas du code : ce qui a été décidé, pourquoi, et ce qui a
été écarté. Les entrées sont groupées par tranche, dans l'ordre chronologique. Une décision
revue reçoit une nouvelle entrée datée plutôt qu'une réécriture.

## Tranche 0, fondations (22 octobre 2026)

**L'entité métier s'appelle `Profession`, l'interface dit « activité ».**
Le premier nom, `Activity`, se lisait comme un journal d'actions de l'utilisateur dans
l'application. `Profession` désigne sans ambiguïté l'activité indépendante (guitare, chant).
Écartés : `Activity`, `Business`, `Workspace`. La migration initiale a été régénérée.

**Activité courante : la session, sinon la plus ancienne du compte.**
L'identifiant en session gagne tant que l'activité appartient toujours à l'utilisateur. Le repli
sur la plus ancienne reste stable quand on ajoute une activité plus tard. Écarté : une activité
par sous-domaine ou par préfixe d'URL, inutile pour un ou deux comptes.

**Modèle `User` personnalisé dès le départ, dans l'app `accounts`.**
Django le recommande : changer de modèle utilisateur après la première migration est très
coûteux. L'avatar et le nom d'affichage s'y sont ajoutés sans friction.

**Python 3.14, pas 3.15.**
Django 6.1 ne supporte officiellement 3.15 qu'à partir de 6.1.3, non publié à cette date. À
revoir à sa sortie : Dockerfile, `pyproject.toml`, `CLAUDE.md`.

**Bootstrap 5.3.8.**
La version 6 n'existait qu'en alpha sur npm.

**uv pour Python, Node 24 copié dans l'image Django pour les assets.**
Une seule image, pas de conteneur Node séparé. SCSS compilé par dart-sass, JS par esbuild.
Écartés : django-compressor, Bootstrap par CDN (SCSS personnalisable voulu).

**Settings découpés par environnement ; `DJANGO_SETTINGS_MODULE` jamais dans `.env`.**
`manage.py` prend `development`, pytest force `test`. Un `.env` unique ne peut ainsi pas faire
tourner les tests sur la base de développement.

**Makefile utilisable depuis l'hôte et depuis le conteneur.**
`IN_CONTAINER=1` bascule entre exécution directe et `docker compose exec` ; `-T` est ajouté
automatiquement hors terminal. Les cibles qui gèrent la stack refusent de tourner dans le
conteneur. Le Dev Container ne lance pas le serveur au démarrage pour qu'une erreur de settings
ne le fasse pas boucler.

**Admin Django activé, réservé à un compte technique.**
Il sert à créer les vrais comptes et leurs activités. Aucune page métier ne passe par lui.

**`django-stubs-ext` en dépendance d'exécution.**
Les settings activent son monkeypatch pour que `ModelAdmin[Profession]` soit valide au runtime
et pas seulement pour mypy.

**Factories appelées par `.create()`.**
factory_boy livre un `py.typed` mais son appel de métaclasse n'est pas typé ; `Factory()` ferait
échouer mypy strict. Les tests relâchent `disallow_untyped_calls`.

**Messages de commit en anglais, sans ligne d'attribution.**
Comme tout le code. L'historique a été nettoyé de toute ligne `Co-Authored-By`.

## Tranche 1, élèves et formules (1er novembre 2026)

**La formule famille et les formules individuelles coexistent.**
Un payeur peut porter une formule famille et un de ses élèves une formule propre en plus ; les
paiements attendus s'additionneront. Écartée : une règle d'exclusivité à valider, qui aurait
empêché le cas réel d'un enfant avec un cours à la carte en plus de la formule famille.

**Statut explicite de l'élève, avec « en pause » ; la date de fin fait foi.**
`Student.status` vaut `active`, `paused` ou `ended`. `end_date` est la borne de facturation ;
le statut est informatif, sauf `ended` qui exige une date de fin. L'effet de `paused` sur les
paiements attendus sera décidé avec la gestion des paiements. Écarté : un statut dérivé des
dates, qui ne pouvait pas exprimer la pause.

**Coordonnées minimales.**
Prénom, nom, e-mail, téléphone, notes, dates et nom de référence. Pas d'adresse postale ni de
date de naissance : la facturation se fait hors de l'application.

**Une page Payeurs et une fiche payeur.**
Sous la section Élèves du menu. Le payeur se choisit aussi depuis le formulaire élève. Écarté :
gérer les payeurs uniquement depuis les fiches élèves, trop indirect pour la formule famille.

**Type de formule `monthly` ou `single_lesson`.**
Un cours à la carte est attribuable à un élève mais jamais à un payeur, et ne génèrera jamais de
paiement attendu.

**Archivage plutôt que suppression ; pas d'historique des prix.**
Une formule déjà attribuée s'archive. Les montants seront copiés sur les enregistrements qui
les portent (paiements attendus, écritures), ce qui rend l'historique des prix inutile.

**Le nom de référence du payeur l'emporte.**
Avec ou sans formule famille : c'est le payeur qui vire l'argent, c'est donc son nom qui
apparaît sur le relevé.

**Un seul modèle `PlanAssignment`, cible élève ou payeur.**
Contrainte « exactement une cible » en base. `starts_on` au premier jour du mois, `ends_on`
facultatif. Au plus une attribution par cible et par mois de début. Écartés : deux modèles
séparés (logique dupliquée), ou une clé générique (moins typée).

**Règles de changement de formule.**
Un changement prend effet au début d'un mois et ferme la précédente le mois d'avant. Un
changement le même mois corrige en place. Une attribution postérieure doit être supprimée
d'abord. La dernière attribution peut être terminée à un mois donné, ou supprimée ; la
suppression ne rouvre la précédente que si ce changement l'avait fermée.

**Pas de suppression d'élève ; payeur supprimable seulement s'il est vide.**
Conformément à la règle du projet de ne jamais perdre de données utilisateur.

**`LessonYear` vit dans `accounts`, pas dans `students`.**
C'est un paramètre de l'activité, géré dans Paramètres comme le seront le jour limite de
paiement et les mots-clés. Le déplacer plus tard coûterait une migration entre apps.

**Mois saisis par deux listes déroulantes (`MonthField`).**
`<input type="month">` n'est pas supporté par Safari ni Firefox sur ordinateur.

**Dates saisies au format ISO.**
`<input type="date">` exige `YYYY-MM-DD` ; le format `fr_CH` par défaut viderait le champ.

**Montants affichés par un filtre `chf` dédié.**
`USE_THOUSAND_SEPARATOR` aurait aussi formaté les années (« 2’026 »). Le filtre produit
`1’234.50 CHF` avec une espace insécable.

**Liste des élèves : actifs et en pause par défaut, 25 par page, HTMX avec repli sans JavaScript.**
Les élèves terminés restent accessibles par le filtre. La restauration d'historique du
navigateur rend la page complète et la réponse porte `Vary: HX-Request`.

## Après la tranche 1 (1er novembre 2026)

**L'activité courante s'affiche en texte dans la barre latérale.**
La pastille dans l'en-tête des pages ressemblait à un bouton. Le nom se lit maintenant sous
« Comptabilité des cours », comme un contexte et non une action.

**Confirmation avant de supprimer une attribution, avec le résultat concret.**
La fenêtre nomme l'attribution retirée et la formule qui redeviendra en cours, ou dit qu'aucune
ne prendra le relais. La règle de réouverture a été déplacée dans un selector partagé par le
service et la fenêtre, pour qu'ils ne puissent pas se contredire. Écartée : une phrase
générique expliquant la règle, jugée incompréhensible.

**Documentation technique en Markdown dans `docs/`, sans outil.**
Prose en français, identifiants en anglais, schémas Mermaid rendus par GitHub et VS Code. Mise à
jour exigée à la fin de chaque tranche. Écartés pour l'instant : MkDocs (possible plus tard sur
les mêmes fichiers), Sphinx (disproportionné), génération automatique de l'API (les docstrings
suffisent).

## Préparation de la tranche 2 (13 novembre 2026)

**Les bons cadeaux et les cours à la carte sont des recettes ponctuelles, saisies librement.**
Un bon cadeau est payé une fois, souvent par quelqu'un qui n'est ni élève ni payeur, et ne
suit aucun rythme mensuel. La recette porte une date, un montant, un mode de paiement et un
libellé libre ; elle n'est attribuée à aucun mois et ne solde jamais une mensualité ni un
arriéré. Le lien avec un élève est facultatif : vide pour un bon acheté avant que le
bénéficiaire ait une fiche, rempli pour un cours à la carte qui doit apparaître sur la fiche.
Écartés : une formule « bon cadeau » (une formule sert à créer des paiements attendus, il n'y
en a pas ici), le décompte des cours consommés sur un bon, et un type dédié pour les
statistiques (le libellé suffit).

**Un élève sans formule n'a aucun paiement attendu.**
Le bénéficiaire d'un bon cadeau peut avoir une fiche avant de s'inscrire à une formule
normale. Les paiements attendus commencent au mois de prise d'effet de sa première formule.

**Les pauses ont des dates de début et de fin ; elles suspendent les paiements attendus.**
Un mois entièrement compris dans une pause n'est pas attendu ; un mois seulement entamé reste
dû en entier, faute de prorata. Un élève peut avoir plusieurs pauses, la dernière pouvant
rester ouverte. Le statut « en pause » devient dérivé d'une pause en cours et n'est plus saisi
à la main. Écarté : un statut purement informatif, l'utilisateur annulant chaque mois de la
pause un par un.

**Pas de « mois de début du suivi ».**
Un élève saisi en cours d'année a ses mois écoulés créés comme les autres ; l'utilisateur
saisit les paiements réellement reçus. Écarté : un mois par activité avant lequel rien n'est
attendu, qui évitait le rattrapage mais laissait les recettes de l'année fiscale incomplètes.

**Quand la période se raccourcit, seuls les mois intacts sont supprimés.**
Un paiement attendu impayé et jamais modifié est une donnée calculée : il est supprimé. Un
mois payé, partiellement payé, annulé ou modifié à la main est conservé et signalé à
l'utilisateur. Écarté : tout conserver (la fiche resterait pleine de mois non dus) et tout
supprimer (perte de saisies de l'utilisateur).

**La formule famille suit l'attribution au payeur, pas les dates des élèves.**
Le payeur n'a pas de date de début ; l'utilisateur clôture l'attribution quand la famille
arrête. Écarté : déduire la période des dates des élèves rattachés.

**Un paiement vise un seul élève, ou un seul payeur pour une formule famille.**
Un versement couvrant plusieurs élèves à formules individuelles est scindé en un paiement par
élève. Une formule famille peut être réglée en plusieurs versements sans que chacun soit
signalé comme anomalie. Écarté : un paiement réparti sur plusieurs élèves.

**« En retard » décrit un mois non réglé après le jour limite.**
Avant le jour limite le mois est impayé, après il est en retard ; une fois réglé il est payé,
avec la mention « payé en retard » si la réception dépasse le jour limite. Le jour limite est
une valeur unique par activité (10 par défaut) ; la modifier recalcule le retard des mois
passés. Écarté : un jour limite par année de cours.

**Le reste d'un paiement trop élevé reste un avoir non attribué.**
Les mensualités entières sont attribuées aux mois suivants de la même année ; le reste, ou ce
qui dépasse la fin de l'année, attend une attribution manuelle. Écarté : créer
automatiquement un mois partiellement payé avec le reste.

**La saisie manuelle se confirme dans le formulaire, sans file « à vérifier ».**
Le formulaire montre l'attribution proposée, que l'utilisateur confirme ou corrige. La file
« à vérifier » est réservée à l'import bancaire.

**Un paiement peut être supprimé, avec confirmation.**
La suppression libère les mois concernés ; changer le montant ou l'élève retire l'ancienne
attribution et en propose une nouvelle. Écarté : interdire la suppression et n'autoriser que
la correction.

**Une écriture comptable n'existe que pour de l'argent réellement reçu ou dépensé.**
La page Comptabilité ne liste jamais de montants attendus. Écarté : créer une écriture par
mensualité attendue.

**Les modes de paiement forment une liste fixe.**
Virement bancaire, TWINT, espèces, autre. Écarté : une liste gérable dans les paramètres,
comme les labels de dépense.

## Tranche 2, paiements attendus et recettes (13 novembre 2026)

**Pas de table d'écritures comptables.**
`LedgerEntry` est une dataclass lue depuis les paiements (et les dépenses à la tranche 3).
Écartée : une table `LedgerEntry` alimentée à chaque paiement, qui dupliquait les montants et
obligeait à garder deux enregistrements synchronisés.

**Le statut d'un mois est calculé, seule l'annulation est stockée.**
Payé, partiellement payé, impayé et en retard dépendent des attributions, du jour limite et
de la date du jour. Écarté : un champ `status` mis à jour par les services, qu'il aurait fallu
recalculer chaque nuit pour le retard et à chaque changement du jour limite.

**`Student.status` ne stocke plus que `active` ou `ended`.**
« En pause » dépend de la date du jour : il est calculé par `student_status`. Une migration
de données a repassé les élèves `paused` à `active`, sans inventer de pause dont les dates
n'avaient jamais été saisies. Écarté : un statut `paused` écrit par les services de pause,
faux dès qu'une pause programmée commence ou se termine sans autre action.

**Le jour limite va de 1 à 28.**
Il existe ainsi dans tous les mois. Écarté : accepter 29 à 31 et ramener au dernier jour du
mois.

**La synchronisation des paiements attendus est un appel explicite, pas un signal.**
Les services de `students` et `accounts` appellent `expected_payments_sync`. Écartés : les
signaux `post_save` (effets invisibles à la lecture du service) et une régénération à la
lecture des pages (une lecture ne doit rien écrire).

**Un mois conservé alors qu'il n'est plus dû porte `is_due=False`.**
Il sort des totaux, des arriérés et des propositions d'attribution, et la fiche l'affiche dans
un encadré. Si la période s'allonge à nouveau, il redevient dû. Écarté : recalculer ce
drapeau à chaque affichage.

**Le formulaire de paiement confirme l'attribution sur la même page.**
On saisit le paiement, les mois ouverts s'affichent avec la proposition, on enregistre. Un
jeton caché (`proposed_for`) identifie ce pour quoi la proposition a été faite : si l'élève,
le montant ou la date changent avant l'enregistrement, une nouvelle proposition est montrée
au lieu d'enregistrer des parts périmées. HTMX rafraîchit le tableau seul ; sans JavaScript,
un bouton recharge la page. Écarté : un assistant en deux pages.

**Supprimer un paiement ou une pause passe par une page de confirmation.**
Aucun JavaScript n'est requis et la page liste les mois concernés. Écartée : une fenêtre
modale par ligne de tableau.

## Après la tranche 2 (22 novembre 2026)

**Le mot « payeur » est conservé, et l'interface explique quand il sert.**
La liste des payeurs ne montre que les personnes qui règlent pour plusieurs élèves ou une
formule famille, ce qui surprend puisque tous les élèves paient. Le sous-titre de la page le
dit désormais, et le champ « Payeur » de la fiche élève précise de le laisser vide si l'élève
paie ses propres cours. Écartés : renommer le concept en « foyer », « payeur commun » ou
« payeur externe » (un mot de plus à apprendre, et « externe » est faux quand le payeur est
lui-même élève), et créer un payeur pour chaque élève (une fiche en double pour la plupart
des élèves, et les paiements de la tranche 2 à reprendre).

**« Payeurs » a sa propre entrée dans le menu.**
Entre « Élèves » et « Formules », avec sa section `payers` dans `nav_section`. Cette entrée
remplace la décision du 1er novembre, qui rangeait la page sous « Élèves ». Écarté : le
bouton « Payeurs » parmi les actions de la liste des élèves, un lien de navigation placé là
où l'on attend des actions.

**Une page d'aide unique, ouverte depuis le bas du menu.**
Le lien « Aide » est épinglé en bas de la barre latérale, à l'écart des sections de travail.
Il ouvre une seule page, avec un sommaire et une section par rubrique. Écartés : une icône
dans la barre du haut à côté des paramètres, des infobulles (invisibles sans survol, trop
courtes pour un exemple), un panneau latéral (un texte long s'y lit mal), une visite guidée
(une dépendance JavaScript de plus) et plusieurs pages d'aide (trop pour le volume actuel).

**Le lien d'aide ouvre la section de la page courante, par convention de nommage.**
Les sections de la page d'aide portent comme identifiant le nom de la rubrique de menu
(`nav_section` : `students`, `payers`, `plans`, `accounting`, `settings`), et le lien ajoute
ce nom en ancre. Une rubrique sans section d'aide ouvre simplement le haut de la page.
Écartée : une table de correspondance entre pages et sections, à tenir à jour à la main.

**Le texte d'aide vit dans un gabarit, et chaque notion a son exemple.**
`accounts/help.html` est une page statique, traduisible comme le reste de l'interface, sans
donnée de l'utilisateur : la vue exige une connexion mais pas d'activité. Le texte est simple
et chaque notion est suivie d'un exemple concret, aux noms et montants fictifs ; un test
vérifie qu'il y a au moins autant d'exemples que de notions. Écartés : des fichiers Markdown
(une dépendance pour les convertir) et un contenu modifiable en base (sans utilité ici).

**Deux filtres par mois dans la comptabilité, nommés « Encaissé en » et « Mois réglé ».**
« Encaissé en » restreint l'année fiscale au mois de réception ; le total de l'année reste
affiché à côté. « Mois réglé » liste les paiements attribués à un mois de cours, quelle que
soit leur date de réception, chacun pour sa seule part de ce mois. Ce sont deux listes
déroulantes. Écartés : les noms « Reçu en » / « Pour les cours de » et « Mois de réception »
/ « Mois de cours », et une rangée de douze boutons, essayée puis jugée trop chargée.

**« Mois réglé » ignore l'année fiscale.**
Choisir un mois réglé met de côté l'année fiscale et « Encaissé en », qui affichent alors
« Toutes » et « Tous les mois » ; changer l'un des deux quitte cette vue. Écarté : combiner
les filtres, car un paiement reçu le 28 décembre pour janvier ne se trouverait que sous
l'année fiscale précédente, alors que le but est de voir tout ce qui règle un mois.

## Préparation de la tranche 3 (22 novembre 2026)

**Les dépenses entrent dans la page Comptabilité dès cette tranche.**
La spécification et le wireframe décrivent une liste mêlée de recettes et de dépenses, avec le
solde. La page Dépenses reste la vue détaillée, par année fiscale et par label. Écarté : garder
la Comptabilité limitée aux recettes jusqu'au compte d'exploitation.

**Les labels se gèrent depuis la page Dépenses.**
Un bouton « Gérer les labels » ouvre leur liste ; la rubrique Dépenses reste surlignée.
Écartés : une carte dans Paramètres (les labels relèvent de la saisie courante, pas du
paramétrage de l'activité) et la création d'un label depuis le formulaire de dépense (un champ
de plus pour un geste rare).

**Pas de justificatif joint.**
Les reçus restent classés hors de l'application, comme les factures. Un champ fichier pourra
s'ajouter plus tard sans toucher au reste. Écarté : un fichier facultatif par dépense, qui
ajoutait le stockage et la sauvegarde des fichiers au périmètre.

**Un label utilisé s'archive, comme une formule.**
Un label archivé quitte la liste déroulante mais reste sur les anciennes dépenses ; la
suppression n'est possible que s'il n'a jamais servi. Écartée : la suppression seule, qui
laissait les vieux labels encombrer la liste.

**Champs d'une dépense : le minimum de la spécification.**
Description obligatoire, label, date de paiement, montant, mode de paiement, notes. Pas de
fournisseur ni de numéro de pièce, et aucun lien avec un élève. Écartés : ces champs, que la
spécification ne demande pas et que le compte d'exploitation n'utilise pas.

**Labels par activité, sans jeu de départ.**
Un compte neuf démarre sans label ; la page Dépenses et le formulaire renvoient vers leur
création. Écarté : créer « Informatique », « Publicité » et consorts à la création de
l'activité, des exemples de la spécification plutôt que les labels réels de l'utilisateur.

**« Encaissé en » garde son nom et s'applique aussi aux dépenses.**
Pour une dépense, le filtre retient le mois de paiement ; l'aide le précise. « Mois réglé » ne
montre que des recettes, une dépense ne réglant aucun mois. Écarté : renommer le filtre
« Mois », qui se confondait avec « Mois réglé ».

## Tranche 3, dépenses (22 novembre 2026)

**Une écriture est une union typée, toujours sans table.**
`LedgerEntry` porte un `kind` (`income` ou `expense`) et l'un des deux enregistrements. Les
montants restent positifs ; le type dit dans quel sens l'argent est allé. Écartée : une table
d'écritures commune, déjà rejetée à la tranche 2.

**Les totaux fiscaux viennent d'un seul selector.**
`fiscal_totals` renvoie recettes, dépenses et solde pour une année ou un mois civil ; la vue ne
soustrait rien. Le compte d'exploitation et le tableau de bord le réutiliseront. Les années
proposées par le sélecteur viennent des paiements et des dépenses.

**Une dépense corrigée ramène à la liste de son année.**
La redirection porte `?year=<année de la dépense>`, pour ne pas retomber sur l'année courante
après la correction d'une dépense ancienne. Un label archivé reste accepté sur une dépense qui
le porte déjà : seul un changement vers un label archivé est refusé.

**Un sélecteur à trois boutons filtre les écritures par type.**
« Tout », « Recettes » et « Dépenses » dans l'en-tête du tableau, sous forme de liens qui
gardent l'année et le mois ; la carte du total correspondant prend un contour accentué et les
totaux ne changent pas. Le sélecteur disparaît en vue « Mois réglé ». Écartés : une quatrième
liste déroulante dans la barre des filtres (il faut l'ouvrir pour voir ce qui est actif) et des
cartes de totaux cliquables (rien n'indique qu'elles se cliquent, et il manque le retour à
« Tout »).

## Préparation de la tranche 3 bis, dépenses périodiques (29 novembre 2026)

**Une tranche insérée avant l'import bancaire.**
Les loyers et abonnements se ressaisissaient chaque mois et rien ne signalait un oubli. La
spécification reçoit un paragraphe « Dépenses périodiques » et la règle « saisies
manuellement » devient « saisies ou confirmées manuellement ». Écarté : attendre la fin des
tranches prévues.

**Une échéance se confirme, elle ne s'enregistre jamais seule.**
Une écriture n'existe que pour de l'argent réellement payé. Une échéance atteinte est proposée
préremplie ; un clic l'enregistre telle quelle, « Ajuster » corrige d'abord la date, le montant
ou le mode. Écartées : la création automatique à la date d'échéance (une écriture pourrait
exister sans que l'argent soit parti, après une résiliation ou un changement de tarif) et un
simple gabarit sans échéance (rien ne signalerait un mois oublié).

**Trois périodicités : mensuelle, trimestrielle, annuelle.**
Elles couvrent les loyers, les factures trimestrielles et les cotisations annuelles. Écarté : un
intervalle libre « tous les N mois », plus souple mais moins lisible dans le formulaire.

**Prévision limitée à la prochaine échéance et au coût annuel.**
La liste des dépenses périodiques montre ce que chacune coûte sur douze mois et le total des
charges en cours. Écarté : un calendrier des douze prochains mois, qui n'apporte rien au suivi
fiscal et pourra s'ajouter avec le tableau de bord.

**Une échéance peut être ignorée.**
Un mois offert ou non prélevé se passe sans créer de dépense. Écarté : obliger à enregistrer
puis supprimer.

**Une dépense périodique appartient à une seule activité.**
Comme toute dépense. Un loyer partagé entre deux activités se saisit dans chacune avec sa part.
Écartée : une clé de répartition entre activités.

**L'import bancaire reste étranger aux dépenses.**
Les débits demeurent ignorés à la tranche 4. Rapprocher les prélèvements des dépenses
périodiques serait une évolution distincte.

## Tranche 3 bis, dépenses périodiques (29 novembre 2026)

**Un pointeur `next_due_on`, pas de table d'échéances.**
Enregistrer ou ignorer avance la date d'un intervalle ; les échéances dues se calculent à
l'affichage. Conséquences acceptées : les échéances se traitent dans l'ordre, une échéance
ignorée ne laisse qu'une ligne de log, et supprimer une dépense ne repropose pas son échéance.
Écartée : une table `RecurringExpenseOccurrence` synchronisée comme `ExpectedPayment`, lourde
pour un simple rappel.

**Aucune tâche planifiée.**
Le calcul se fait quand la page Dépenses s'affiche. Écartés : Celery ou un cron, hors de la
pile retenue.

**Le jour d'ancrage `due_day` est stocké à part.**
Sans lui, une échéance du 31 ramenée au 28 février resterait au 28. Il n'est recalé que lorsque
l'utilisateur déplace lui-même la prochaine échéance. Écarté : le déduire de `next_due_on`.

**L'échéance visée voyage avec le formulaire.**
Les boutons postent `due_on` ; le service verrouille la ligne et refuse si ce n'est plus la
prochaine échéance. Un double clic n'enregistre donc qu'une dépense. Écarté : agir sur « la
prochaine échéance » sans la nommer.

**Une échéance ne s'enregistre qu'une fois sa date atteinte.**
Une dépense payée d'avance se saisit à la main. Écarté : proposer la prochaine échéance en
permanence, au risque d'enregistrer de l'argent pas encore payé.

**La dépense garde la description et le label du gabarit.**
« Ajuster » ne propose que ce qui varie d'une fois à l'autre : date, montant, mode, notes. La
dépense enregistrée reste modifiable ensuite comme n'importe quelle autre. Écarté : rouvrir le
formulaire de dépense complet à chaque échéance.

**Un gabarit utilisé se termine, il ne se supprime pas.**
Même règle que les labels : la suppression n'est possible que si aucune dépense n'en est issue,
sinon on saisit une date de fin. La clé `Expense.recurring_expense` est protégée. Écartée : une
suppression qui détacherait les dépenses de leur origine.

**Un label porté par un gabarit ne se supprime pas ; archivé, il bloque l'enregistrement.**
Le message invite à réactiver le label ou à en choisir un autre sur la dépense périodique.
Écarté : enregistrer malgré tout sous un label archivé, contraire à la règle des dépenses.

**Les échéances dues s'affichent sur la page Dépenses, pas dans la comptabilité.**
Un cadre en tête de liste, quelle que soit l'année fiscale affichée, avec les trois boutons. La
gestion des gabarits s'ouvre par « Dépenses périodiques », à côté de « Gérer les labels ».
Écarté : les mêler aux écritures, qui ne montrent que de l'argent réellement payé.

**Les montants saisis sont arrondis aux 5 centimes.**
Le navigateur compte les pas à partir du minimum : avec un minimum de 0.01 et un pas de 0.05,
Chrome refusait 15.00 ou 450.00 dans les formulaires de paiement et de dépense, défaut présent
depuis la tranche 2 et découvert en testant cette tranche. Le pas reste 0.05 et le minimum
passe à 0.05 ; le formulaire refuse aussi côté serveur un montant comme 9.99, avec un message
qui demande de l'arrondir. La même règle s'applique au prix d'une formule, pour que les
paiements attendus qui en découlent restent sur la grille des 5 centimes. Écarté : un pas de 0.01, qui acceptait tous les centimes alors que
les montants se règlent arrondis aux 5 centimes.

**« Tout enregistrer » confirme les échéances en retard d'une ligne.**
Après une longue absence, chaque échéance demandait un clic et un rechargement. Le bouton,
affiché quand plusieurs échéances d'une même dépense périodique attendent, les enregistre
ensemble à leur date et au montant prévu ; la confirmation reste un geste de l'utilisateur.
Écartés : un bouton global pour toutes les dépenses périodiques (on validerait sans regarder
ligne par ligne) et des cases à cocher par échéance (interface lourde pour un cas rare).

**Les onglets de type de la comptabilité rafraîchissent le tableau sans recharger la page.**
Un clic sur « Tout / Recettes / Dépenses » rechargeait la page entière et ramenait en haut,
alors qu'on était peut-être en train d'inspecter une ligne. Les trois liens passent par HTMX,
sur le modèle de la liste des élèves : la vue renvoie les totaux et le tableau seuls, l'URL
est poussée dans l'historique et le lien simple reste le repli sans JavaScript. Les sélecteurs
d'année et de mois gardent le rechargement complet, car « Mois réglé » change la forme de la
page entière. Écartés : une ancre dans l'URL (on retombe en tête de tableau, pas sur la ligne
regardée) et un filtrage Alpine côté client (le filtre métier et les libellés seraient
dupliqués en JavaScript, et l'URL ne refléterait plus la vue affichée).

## Après la tranche 3 bis (29 novembre 2026)

**Plus de bouton « Filtrer » sur la liste des élèves.**
La recherche et le filtre de statut rafraîchissent déjà le tableau à chaque changement ; le
bouton, repli prévu pour un navigateur sans JavaScript, restait affiché en permanence sans
rien apporter. Il est supprimé et la recherche occupe sa place. Sans JavaScript, la touche
Entrée dans le champ de recherche envoie toujours le formulaire. Écarté : le garder dans une
balise `<noscript>`, comme sur les pages Dépenses et Comptabilité.

## Tests de bout en bout (29 novembre 2026)

**Playwright en Python, avec pytest.**
Les 356 tests existants envoient les données directement au serveur : ils n'ont pas vu que le
navigateur refusait les montants ronds. Playwright pilote un vrai Chromium, attend seul les
rafraîchissements HTMX et s'écrit en Python, ce qui permet de réutiliser les factories.
Écartés : Playwright en JavaScript (pas d'accès aux factories, données à préparer par
l'interface) et Selenium (attentes à gérer à la main, tests plus fragiles).

**Chromium headless dans l'image de développement.**
Tests et serveur tournent dans le même conteneur. Seule la variante headless est installée
(`--only-shell`) ; l'image de développement passe tout de même de 669 Mo à 1,47 Go. L'image de
production n'est pas concernée. Écarté : un service Docker séparé, qui aurait demandé une
seconde image avec les mêmes dépendances Python.

**Une commande séparée, exigée en fin de tranche.**
`make e2e` dure une vingtaine de secondes ; `make test` reste à dix secondes pour le travail
courant. Une tranche n'est terminée que si `make e2e` passe et couvre les parcours principaux
de ses nouveautés. Écartés : tout lancer dans `make test`, et une commande facultative.

**Les parcours principaux, pas l'exhaustivité.**
Connexion et séparation des données, formules, élèves, payeur et formule famille, paiements et
répartition, annulation d'un mois, recette ponctuelle, filtres de la comptabilité, dépenses et
labels, dépenses périodiques, arrondi aux 5 centimes, paramètres et aide. Les refus métier et
les cas limites restent couverts par les tests de services et de vues. Écartés : une simple
série de fumée, et une suite exhaustive plus longue à maintenir.

**Chaque test crée ses données, sur la base de test.**
Les factories suffisent et gardent les tests indépendants du seed et de la base de
développement. Les dates sont fixes et passées (2026) pour que le résultat ne dépende pas du
jour où la suite tourne. Écarté : rejouer le seed, dont les dates sont relatives à aujourd'hui.

**Connexion par cookie de session, sauf pour le test de connexion.**
La fixture `signed_in` pose le cookie d'un client de test : inutile de repasser par le
formulaire à chaque parcours. Un test dédié vérifie le formulaire lui-même.

**`DJANGO_ALLOW_ASYNC_UNSAFE` pour ces tests seulement.**
L'API synchrone de Playwright garde une boucle d'événements active dans le fil du test, que
Django prend pour un contexte asynchrone et où il refuse l'ORM. La variable est posée dans
`core/e2e/conftest.py` ; le reste de la suite ne la voit pas.

## Préparation de la tranche 4, import bancaire (29 novembre 2026)

**Un cas évident crée le paiement dès l'import.**
La spécification disait à la fois « l'attribution automatique s'applique » et « confirmer avant
validation ». Quand le nom désigne une seule cible et que le montant règle exactement des
mois dus, le paiement est créé, marqué « attribué automatiquement » et reste modifiable. Tout
le reste attend dans « à vérifier ». Écarté : tout faire confirmer, avec un bouton « Tout
confirmer », un clic de plus à chaque import pour des cas sans doute.

**Des noms de référence supplémentaires, appris à la confirmation.**
Le second parent fait parfois le virement. Élèves et payeurs gardent leur nom de référence et
peuvent en avoir d'autres, ajoutés depuis la fiche ou par la case « Retenir ce nom » quand
l'utilisateur rattache une transaction à la main. Écartés : un seul nom (le virement
retombait dans « à vérifier » à chaque import) et des noms gérés seulement sur la fiche.

**Les montants importés sont arrondis aux 5 centimes.**
Le paiement porte le montant arrondi, comme tout montant de l'application ; la transaction
garde le montant exact, qui sert à la reconnaître lors d'un réimport. Écarté : garder le
montant exact dans le paiement, que les formulaires auraient ensuite refusé.

**Un paiement déjà saisi à la main se rapproche au lieu de se dédoubler.**
Même cible, même montant, virement bancaire, trois jours d'écart au plus : la transaction
passe en « à vérifier » avec le choix « C'est ce paiement ». Écarté : ne rien détecter et
laisser l'utilisateur supprimer le doublon, au risque de fausser les recettes.

**Les débits et le fichier ne sont pas enregistrés.**
Les débits sont des achats personnels sans utilité ici : l'import les compte et les oublie. Le
CSV n'est pas conservé non plus. Écarté : tout stocker et masquer, qui gardait en base des
données privées sans usage.

**Un fichier illisible est refusé en bloc.**
Structure inconnue, date ou montant illisible, monnaie autre que le franc : rien n'est
enregistré et le message donne le numéro de ligne. Écarté : importer les lignes lisibles, qui
laissait un relevé à moitié traité.

**Les doublons se comptent par occurrence.**
L'identité d'une transaction est date, montant exact et texte de notification. Deux
transactions identiques sont deux transactions : un réimport n'ajoute que celles qui manquent
au compte. Écarté : une contrainte d'unicité, qui aurait fusionné deux vrais virements
identiques du même jour.

**Les noms se comparent sans tolérance aux fautes de frappe.**
Ordre des mots, accents, casse et coupures parasites sont absorbés ; une lettre différente ne
l'est pas. Un quasi-nom retombe dans « à vérifier » par les autres signes. Écartée : une
distance d'édition, source de fausses correspondances entre noms voisins.

**Un import appartient à l'activité courante.**
Il ne cherche que parmi ses élèves. Un compte bancaire partagé entre deux activités s'importe
dans chacune. Écarté : répartir un fichier entre plusieurs activités.

## Tranche 4, import bancaire (29 novembre 2026)

**Le statut d'une transaction est dérivé, pas stocké.**
Non professionnelle par un drapeau, attribuée si un paiement la porte, à vérifier sinon.
Supprimer ou détacher un paiement renvoie la transaction dans « à vérifier » sans code dédié.
Écarté : un champ `status`, qu'il aurait fallu tenir à jour depuis `accounting`.

**Le lien est une clé sur `Payment`, pas un modèle de rapprochement.**
`Payment.bank_transaction` suffit : une transaction scindée porte plusieurs paiements, et la
règle « date et montant figés » se lit sur le paiement lui-même. Le glossaire remplace
`Reconciliation` par `match`. Écarté : un modèle `Reconciliation` entre les deux, sans donnée
propre à porter.

**Détacher et supprimer se font paiement par paiement.**
Le plan prévoyait une annulation globale qui aurait supprimé les paiements créés par l'import
et détaché ceux saisis à la main. Rien ne distingue les deux de façon sûre sans un champ de
plus. L'onglet « Attribuées » propose donc pour chaque paiement « Modifier », « Détacher »
(le paiement reste) et « Supprimer » (il disparaît) ; dans les deux derniers cas la
transaction revient à vérifier. Écartée : l'annulation globale, qui aurait pu supprimer sans
le dire un paiement saisi à la main.

**Un paiement venu de la banque garde sa date et son montant.**
Ce sont les faits du relevé. Le service refuse de les changer et le formulaire les affiche
désactivés ; l'élève et la répartition restent corrigeables. Écarté : tout laisser modifiable,
ce qui aurait permis un paiement ne correspondant plus à sa transaction.

**« C'est ce paiement » donne au paiement la date du relevé.**
La date de réception est celle où l'argent est arrivé, et elle fixe l'année fiscale. Écarté :
garder la date saisie à la main, approximative par nature.

**La répartition proposée s'applique à la confirmation.**
La page de vérification montre les mois que le paiement réglerait, puis crée le paiement avec
cette répartition ; une correction se fait ensuite sur le formulaire de paiement, qui existe
déjà. Écarté : refaire sur cette page le tableau de répartition du formulaire de paiement.

**Trois lignes pour scinder un virement.**
Un virement couvre rarement plus de quelques élèves ; trois lignes fixes évitent du JavaScript.
Écarté : un nombre de lignes libre.

**Les crédits d'un fichier sont traités du plus ancien au plus récent.**
Le fichier les liste dans l'ordre inverse. Sans ce tri, le virement d'octobre réglerait
septembre et celui de septembre octobre, avec de fausses mentions de retard.

**Le nom n'est cherché dans la communication qu'à défaut d'expéditeur reconnu.**
L'expéditeur est le signe le plus fort. Chercher dans les deux à la fois ferait de « pour
Bruno » dans la communication d'Alice une correspondance double. Écarté : réunir les deux
zones.

**Les mots-clés sont un champ de l'activité.**
Un texte, un mot par ligne, avec la liste de la spécification comme valeur par défaut, sur le
modèle du jour limite de paiement. Écarté : une table de mots-clés, lourde pour huit mots.

**Le résumé d'import ne cite que ce qui s'est produit.**
Les compteurs à zéro sont omis. Écarté : tout citer, ce qui donnait « 0 transactions » faute
de catalogue de traduction pour le pluriel français.
