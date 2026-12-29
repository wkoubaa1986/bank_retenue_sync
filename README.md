# Bank Retenue Sync

Automatisation bancaire et fiscale pour ERPNext (société Aquaworld & Servicing) :

- **Banque Zitouna** — registre des mouvements, identification, solde par capture, frais mensuels ;
- **BIAT** (depuis le 16/11/2026) — les mouvements du compte BIAT entrent au même registre, chacun
  portant sa banque (`BRS Bank Movement.banque`). `bank/biat.py` les importe (service
  `/jobs/biat/mouvements/export`, ou le fichier d'export) et RECONNAÎT chaque ligne : remise de chèques
  et son numéro de bordereau, commission de la remise, versement d'espèces ; un libellé inconnu sort
  « à vérifier ». Page « Identification bancaire » : choix de la banque en tête des filtres. Rien
  n'est créé pour la BIAT (ni écriture ni encaissement) : l'Encaissement Paiement vise encore le
  compte Zitouna. Tout le reste de l'app ne lit que Zitouna (`registry.BANQUE_DEFAUT`), sauf la
  Facturation mensuelle (voir plus bas) ;
  ses frais vont dans une écriture mensuelle À PART (« BIAT frais bancaires MM-AAAA », tout en
  « Frais bancaire », même interrupteur et mêmes règles de remplacement que les frais Zitouna). Cette
  écriture absorbe aussi les petits écarts des encaissements identifiés (≤ 5 DT, dans les deux sens :
  `ecart_a_absorber`), pour que le compte BIAT retombe sur la banque ; au-delà, l'écart reste affiché ;
- **Bordereaux de remise** — `BRS Bordereau Remise` : le scan du bordereau remis à la banque (BIAT ou
  Zitouna ; chèques, traites, espèces), rangé avec sa banque, son numéro et sa date. Depuis la caisse
  journalière (bouton « Bordereaux de remise », app customization_app), on donne seulement le scan —
  photo ou fichier (`deposer`) : l'IA y lit aussi la banque, le numéro, la date et la nature, et le
  bordereau est collecté tout seul (`collecter_par_ia`). Si elle ne peut pas l'identifier (banque
  illisible, numéro du nom de fichier différent du numéro imprimé, panne), la saisie à la main est
  proposée, préremplie ; le nom du fichier rangé à la façon de l'entreprise (« Ordre de versement
  Chèques Bq BIAT-7473685-du 09-11-2026.pdf ») fait foi pour la banque, le numéro et la date. Depuis
  la liste, la fiche se saisit à la main et la lecture suit. En arrière-plan, l'IA lit le scan
  (`ai/bordereau_extract` : page recadrée sur le bordereau, écriture manuscrite, modèle du réglage
  « Modèle IA de lecture des bordereaux », gpt-6.1-sol par défaut), liste les chèques ou les traites
  et cherche chacun parmi les paiements d'ERPNext (`api/bordereaux.rapprocher` : même numéro, numéro
  à un chiffre près avec le même montant, montant unique du portefeuille, pièce déjà sortie du
  portefeuille). Chaque ligne sort « Trouvé », « À vérifier » (l'écart est dit) ou « Introuvable » ;
  un écart de montant sous 1 DT sur le bon numéro est un arrondi : noté, pas signalé. La personne qui
  remet le bordereau ne voit qu'un verdict — « Tout est bon » ou « À signaler », avec une phrase par
  chose à signaler (champ `a_signaler`) ; le détail pièce par pièce est réservé au contrôle.
  C'est un contrôle : rien n'est comptabilisé, une lecture ratée laisse le bordereau collecté, et
  l'on peut corriger une ligne sur la fiche puis « Revérifier dans ERPNext ». L'identification d'une
  remise BIAT reprend ce résultat dans sa raison ;
- **Remises de chèques BIAT, flux continu** — la BIAT ne publie pas le détail de ses remises : le
  bordereau collecté en tient lieu. Dès que la remise est créditée (libellé « … borde : <n°> ») ET que
  son bordereau est collecté sans rien à signaler, `bank/biat.encaisser_remises` crée l'Encaissement
  Paiement de ses chèques avec « Banque de dépôt » = BIAT (champ `custom_banque_depot`, patch
  `banque_depot_encaissement`) et le soumet (même interrupteur `encaissement_auto_submit` que
  Zitouna) : le server script « Traitement des encaissement » (customization_app) porte alors chaque
  chèque de « Chèques - A&S » au compte BIAT avec « BR:<n°> », et la ligne passe « Identifié ».
  Déclenché par le dépôt du bordereau et par chaque vérification bancaire (relevé BIAT par le robot
  si « Relevé BIAT automatique » est coché). Tolérance : 1 DT par chèque entre le crédit de la
  banque et les paiements ; l'écart est tracé (« Toléré ») et affiché sur la ligne. Ce qui n'est pas
  sûr n'est pas encaissé, et la raison se lit sur la ligne (« pas encaissé : … ») ;
- **Remise BIAT sans bordereau** — sur la ligne d'une remise de chèques pas encore encaissée, le bouton
  « Encaisser sans bordereau » liste les chèques du portefeuille, coche ceux que le montant désigne
  (`bank/biat.proposer_cheques` : chèque seul à ce montant, ou combinaison unique), et crée
  l'Encaissement Paiement (banque de dépôt BIAT, soumis) avec les mêmes contrôles que le flux
  automatique (`encaisser_remise_manuelle`) ;
- **Cartes (terminal de paiement BIAT)** (depuis le 17/11/2026) — la banque annonce chaque remise du
  terminal par deux courriels (`dsi.monetique@biat.com.tn`, source `biat_monetique`) : le « Relevé
  Monétique » (chaque transaction, avec son n° d'autorisation) et l'« Avis Crédit » (brut − commission −
  TVA = net versé). `bank/monetique.py` lit les deux PDF sans IA (texte reconstitué par la position des
  mots, totaux recalculés), range une fiche `BRS Remise TPE` par remise, et cherche le paiement de chaque
  transaction : le n° d'autorisation est la référence que la caisse saisit sur le paiement « Carte de
  crédit ». Verdict « Tout est bon » / « À signaler » ; les paiements par carte que la banque n'a pas
  encore relevés sont listés. Sur le relevé BIAT, le crédit d'une remise se reconnaît par son MONTANT net
  (ou celui de la journée, ou le brut), dans une fenêtre de jours autour de la date de traitement —
  jamais par l'égalité des dates : la date de traitement n'est pas la date de valeur. La ligne passe
  « Identifié non comptabilisé » et désigne la fiche. Lu à chaque vérification planifiée ; bouton
  « Cartes (TPE) » sur les deux bandeaux et « Relire les courriels BIAT » pour les PDF.
  Libellés réels (17/11/2026) : « Reglement Affilie BIAT TPE : … Remise : <date>-<affiliation>-<bordereau> »
  crédite le BRUT (le bordereau du libellé désigne la remise), « COM TVA REF REMISE AFF … » prélève la
  commission à part ;
- **Terminal Zitouna** — `bank/tpe_zitouna.py` traite les crédits nationaux « REM COMMERCANT NAT ».
  Une commission « COMMISSION SUR REMISE AC-… » de même référence rejoint les frais mensuels.
  Le taux affiché est le montant prélevé divisé par le brut. « COMM TRANSACTION TPE » reste un frais distinct.
  La vérification planifiée traite les cartes Zitouna après les autorisations BIAT. Elle diffère le rapprochement
  si les courriels BIAT sont illisibles. Le reclassement seul de Zitouna ne crée aucune pièce.
  Une seule somme exacte au millime des paiements validés sur le compte d’attente, strictement antérieurs
  au crédit et libres dans les deux banques, permet de créer la fiche et son écriture. La référence du crédit
  tient lieu de numéro de remise. Le débit de Zitouna égale le brut, avec un crédit du compte d’attente par
  paiement. La soumission suit le réglage habituel. Le retour des commissions ne recrée aucune écriture.
  Une somme concurrente, un doute avec une transaction BIAT, une recherche trop coûteuse ou l’absence de
  solution laissent la remise à vérifier. Dans **Cartes (TPE)**, les responsables peuvent désigner les paiements.
  Le serveur vérifie de nouveau le total et la disponibilité avant de créer l’écriture. Une fois les deux
  terminaux en service, le seul montant ne suffit plus à attribuer un paiement à la BIAT.
  La caisse ne demande pas le terminal. Pour reprendre un paiement déjà affecté à Zitouna, le relevé
  BIAT doit fournir une autorisation sans ambiguïté, un montant concordant à un millime près et une
  date d’achat à cinq jours au plus de la date de caisse. Une preuve incomplète reste à vérifier.
  Une preuve complète prime même sur un choix manuel, indiqué dans le motif. L’écriture entière
  est annulée ou le brouillon retiré. La BIAT reçoit les paiements désignés et les autres sont libérés.
  L’écriture annulée et la fiche portent un commentaire daté et signé. La remise reste à reprendre.
  Si la pièce est déjà pointée ou si l’annulation est refusée, le rapprochement et son écriture restent
  en place. La transaction BIAT attend la libération du paiement. Le contrôle continue pour les
  autres transactions de la fiche, sans réenregistrer une fiche inchangée. Si la caisse corrige la
  référence, la date ou le montant du paiement retenu et que la preuve ne correspond plus, le robot
  recherche à nouveau le paiement BIAT dès ce passage, même après 45 jours. La dernière demande
  disparue ferme l’alerte Zitouna avec un commentaire et remet le compteur à zéro. En cas de refus
  d’annulation, la notification regroupe les paiements réclamés dans le passage et précise la cause.
  Dans **Cartes (TPE)**, les responsables peuvent **Écarter la réclamation** en indiquant un motif.
  Ce choix maintient l’écriture Zitouna. Il ne vaut que pour la ligne BIAT affichée, son autorisation,
  sa date, son montant, le paiement et l’écriture désignés. Les deux fiches gardent la trace de la décision.
  Le ticket BIAT reste à vérifier tant qu’il manque un paiement. **Défaire le rapprochement** permet de
  libérer la remise à la main. Après annulation dans le journal, utiliser **Rechoisir les paiements**.
  Dans les deux cas, le dialogue annonce combien de réclamations écartées seront réexaminées
  à la libération des paiements. La remise en garde un commentaire. Si le nombre a changé, actualiser
  les cartes avant de confirmer. Reconstituer le total exact et valider sur la fiche existante.
  Si la pièce jointe a échoué, relire le même ticket BIAT conserve sa ligne et sa décision.

  Un refus d’écriture automatique laisse passer les autres remises. Un gel ou un refus de validation
  exige une reprise manuelle. Pour un verrou ou une coupure, le robot fait au maximum trois tentatives
  au total, une par passage, avant de demander une intervention. Chaque échec est inscrit dans
  **Error Log**. À l’ouverture de l’incident et au passage en manuel, les responsables retrouvent
  une notification Desk liée à la fiche, même hors connexion. Le journal des vérifications indique
  les remises concernées. Les bandeaux restent orange jusqu’à la reprise. Un échec de rapprochement
  sur une fiche BIAT laisse les autres fiches se poursuivre si le retour au point de sauvegarde
  réussit. Après trois échecs de lecture verrouillante, **Reprendre le contrôle BIAT** relance
  le rapprochement de cette fiche. Une preuve complète peut alors entraîner une annulation.
  Si la panne persiste, l’écran et le commentaire de reprise indiquent le nouvel échec.

  Le passage planifié valide les nouvelles fiches importées avant de chercher les paiements.
  Si la transaction entière disparaît, le traitement abandonne les résultats annulés. Les contrôles
  BIAT restants sont reportés. Une relecture manuelle ne compte plus les imports annulés. Après un
  rollback complet ou une reconnexion, le robot consigne l’échec dans **Error Log** et valide
  l’incident dans une transaction séparée. Pour la création d’écritures Zitouna, il isole chaque
  remise en cause et recalcule les possibilités des autres remises du lot dès le même passage.
  Le compteur appartient à la remise Zitouna pour une création d’écriture ou un refus
  d’annulation isolé. Il appartient à la fiche BIAT
  pour un verrou à la lecture ou la perte de toute la transaction de rapprochement. Si la base reste
  inaccessible, seul le journal local peut recevoir la trace. Ni le compteur ni les avis en base
  ne peuvent alors être enregistrés.

  Synchroniser **BRS Remise TPE Transaction** pour disposer du champ `reclamation_ecartee` et du geste
  associé. Le compteur `BRS Remise TPE.essais_automatiques` suit les échecs. Le champ
  `BRS Remise TPE Transaction.paiement_retenu` identifie le paiement dès le premier refus, sans le
  réserver deux fois.
  Le bandeau BIAT compte les encaissements par carte validés sans remise sur le compte d’attente
  (banque inconnue, sans limite d’ancienneté) et sur le compte BIAT directement (depuis J−120).
  Seul le compte d’attente alimente les propositions Zitouna et la comparaison au grand livre.
  Les cartes sans relevé de plus de sept jours déclenchent le signal orange.
- **Annulations de paiements par carte** — une paire déjà identifiée peut être séparée. Le crédit
  séparé permet de choisir le bon débit de même banque, référence et montant. La confirmation affiche
  les pièces à contrôler et refuse tout changement de cette liste. Le serveur refuse de confirmer
  une paire déjà identifiée. Pour une décision illisible, **Effacer la décision** exige les droits
  de gestion et un motif. Le commentaire reste sur la ligne et la référence est reclassée.
- **Arrêté Zitouna** — Dans **D’où vient l’écart ?**, la première capture du lendemain sert de base.
  On retire le net des mouvements déjà importés lors de cette lecture et datés après l’arrêté,
  y compris ceux du lundi visibles le week-end. Si cette capture manque, on prend la dernière du
  jour demandé et on ajoute les mouvements datés de ce jour importés après elle.
  Si les deux jours manquent, on ajoute à la dernière capture antérieure le net des mouvements importés après elle
  jusqu’à la fin du jour demandé. Les heures de création dans Frappe servent à comparer les imports
  et les captures. Une date d’opération postérieure à la capture est signalée. L’écran indique
  la méthode et la correction. Les estimations restent à vérifier sur le relevé et ne sont jamais archivées.
- **Cartes : comptabilité (« option A », 17/11/2026)** — un paiement REÇU par carte va au compte d'attente
  « Cartes à encaisser - A&S » (réglage « Compte d'attente des cartes », créé par le patch
  `cartes_compte_attente`) : `monetique.diriger_paiement_carte`, branché sur `Payment Entry.before_validate`,
  une seule règle pour tous les écrans de saisie (ils visent tous un compte de banque) ; un paiement ÉMIS par
  carte n'est pas touché. Quand la banque crédite la remise, `monetique.comptabiliser` passe l'écriture
  (référence = nom de la fiche) : Dr BIAT ce qui est crédité, Dr Frais bancaire la différence si la banque
  crédite le net, Cr compte d'attente le brut — seulement si chaque transaction a son paiement, validé, au
  bon montant et sur le compte d'attente (sinon la fiche dit pourquoi). La commission prélevée à part est un
  frais bancaire BIAT comme un autre (écriture mensuelle), et sa ligne porte son TAUX par rapport au montant
  des transactions de la remise (« 23,040 = 3,00 % des 768,000 ») ; la fiche cumule les frais réellement
  prélevés. Les paiements par carte saisis avant la règle sur un compte de banque sont ramenés une fois au
  compte d'attente (`rapatrier_paiements`, réécriture des écritures du paiement). Le solde du compte
  d'attente = ce que la banque n'a pas encore versé.
  ⚠️ Déploiement : customization_app d'abord ou avec (sa facturation doit connaître le compte d'attente,
  `facturation_numbering.COMPTES_BANCAIRES` et le script « Facturation Auto ») — tant que le script en base
  ne nomme pas le compte, la règle reste éteinte (`monetique.facturation_prete`) ;
- **Traites encaissées à la BIAT** — même logique que Zitouna (`bank/biat.encaisser_traites`, règle
  `enc_effet`) : le crédit « Encaissement effet tunisie <n° de traite> » (vu le 24/12/2026) désigne le
  paiement qui attend sur « Traite Bancaire - A&S » sous ce numéro ; un Encaissement Paiement par traite
  est créé avec la banque de dépôt BIAT puis soumis, et le paiement va au compte BIAT avec
  « / RE:<référence bancaire> ». Écart ≤ 1 DT toléré ; au-delà, brouillon avec écart bloquant à arbitrer.
  Sans traite en attente sous ce numéro, rien n'est écrit : la ligne le dit (« À vérifier ») ;
- **Virements reçus à la BIAT** — même logique que Zitouna, même code (`bank/biat.encaisser_virements`) :
  le client est identifié sur le libellé (noms appris des virements des deux banques, alias,
  ressemblance, IA), le montant est réparti sur ses dettes (exacte, sous-ensemble, FIFO partiel), un
  Encaissement Paiement par virement est créé avec la banque de dépôt BIAT puis soumis ; le paiement
  porte « <référence bancaire> - BIAT » et va au compte BIAT. Ce qui n'est pas tranché reste sur la
  ligne avec sa raison (« pas encaissé — client non identifié… »). La vérification bancaire traite
  les deux banques à chaque passage ;
- **Tableau de bord par banque** — la page d'identification affiche EN PERMANENCE un bandeau par
  banque (Zitouna, BIAT), quelle que soit celle dont on regarde les mouvements : solde de la banque,
  solde ERPNext, écart, écart projeté. Pour la BIAT (`bank/biat.tableau_solde`), le solde est lu en
  chiffres par le robot (`BRS Solde Bancaire`, champ `banque`) ou, à défaut, c'est le cumul du relevé
  depuis l'ouverture du compte ; « D'où vient l'écart ? » le décompose : au relevé mais pas encore
  comptabilisé, petits écarts des encaissements, mouvements écartés, hors relevé, reste inexpliqué ;
- **Retenue à la source (TEJ)** — certificats reçus (ingestion, rapprochement, imputation) et
  **émis** (déclaration d'un certificat fournisseur depuis la facture d'achat, suivi du dépôt) ;
- **Achats locaux** — contrôle des factures sur scan (OpenAI), retenue 1 %, matricule fournisseur ;
- **Dépenses automatiques** — Total, Aramex, honoraires, CNSS, carte technologique, en brouillon ;
- **Partenaire Economiq** — échéancier, consolidé, règlements, rapport mensuel sur la fiche client ;
- **Facturation mensuelle** — dossier de clôture pour le comptable. Les DEUX banques (09/12/2026) :
  l'onglet « Mouvements bancaires » choisit la banque (`cloture.get_banque(banque=)`, un bouton par
  banque avec ses mouvements du mois et ce qui reste à traiter), et le classeur « Identification
  Bancaire » du dossier porte une feuille par banque (« Banque Zitouna » toujours, « Banque BIAT »
  dès qu'elle a un mouvement dans le mois). La colonne Règlement d'une remise BIAT nomme ses chèques :
  les paiements « BR:<n°> » sont cherchés sur le compte de la banque du relevé
  (`reglement.compte_de_la_banque`). Le relevé PDF reste Zitouna seul (pas encore de relevé PDF BIAT).

Tout passe par le microservice **tej-bank-service** (FastAPI + Playwright, dépôt
`wkoubaa1986/gestion-bank-retenue`), joint via `service_url` / `service_token` des réglages
(défaut `http://tej-bank-service:8080`). Le coupe-circuit `Bank Retenue Sync Settings.enabled`
(défaut **0**) rend tout le scheduler inerte tant qu'il n'est pas coché.

## Installation

```bash
bench get-app https://github.com/wkoubaa1986/bank_retenue_sync.git --branch main
bench --site <site> install-app bank_retenue_sync
bench --site <site> migrate
```

Nécessite ERPNext (`required_apps`). Après une première installation sur un site existant, jouer
les patches de politique (non exécutés par `install-app`) :

```bash
bench --site <site> execute bank_retenue_sync.patches.politique_regularisation_ras.execute
bench --site <site> execute bank_retenue_sync.patches.politique_achat_local.execute
```

## Exploitation

- `AUTOMATION_HANDOFF.md` — les flux automatiques, le mapping comptable, les clés de config.
- `HANDOFF.md` — le microservice et les pièges des portails (partiellement daté, voir en-tête).

## Tests

```bash
# Fonctions pures, sans site :
for module in achat emis facturation especes biat monetique tpe_zitouna rapport; do
  python -m unittest "bank_retenue_sync.tests.test_${module}" || exit 1
done
```

⚠️ Dette connue : 11 des 16 modules historiques (`test_cartes`, `test_ecarts`, `test_virements`…)
échouent depuis avant 08/2026 sur du code inchangé — la CI ne porte que sur les modules sains
ci-dessus, jusqu'à résorption.

## License

mit
