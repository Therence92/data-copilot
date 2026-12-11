# 📊 Data Copilot commercial

** Essayer la démo en ligne : https://data-copilot-thierry.streamlit.app**

<img width="1325" height="846" alt="Copilote KPI - CA et taux de marge par région" src="https://github.com/user-attachments/assets/4b43e149-da9f-41ba-8787-cc0f1ecc71d4" />

<img width="1347" height="787" alt="Qualité des données" src="https://github.com/user-attachments/assets/351ade03-c549-45f5-a675-95ebaeb8673d" />

<img width="1341" height="632" alt="Commentaire CODIR" src="https://github.com/user-attachments/assets/4b8676ff-17bc-4faa-bd45-2aeab7c48728" />

**Fiabiliser la donnée → l'explorer en langage naturel → la commenter pour la direction.**

Un assistant IA pour Data Analyst, en trois modules, qui fonctionne sur **deux bases au choix**
(liste « Source de données » dans la barre latérale) :

- **Base fictive (démo, par défaut)** : ventes B2B, clients, groupes Grands Comptes, produits, objectifs,
  avec des erreurs glissées volontairement ;
- **Olist (données réelles)** : près de 100 000 commandes d'une place de marché brésilienne (2017-2018).

Les trois modules :

| Module | Ce qu'il fait | Qui calcule ? |
|---|---|---|
| 🧹 **Qualité des données** | Contrôle chaque table et la cohérence entre tables (doublons approximatifs, SIRET invalides, champs vides, clés orphelines, valeurs aberrantes). Score de fiabilité /100, export Excel des anomalies, plan d'action priorisé. | Python (règles), le LLM priorise |
| 💬 **Copilote KPI** | Question en français → SQL → résultat → réponse + graphique. Corrige lui-même ses requêtes en cas d'erreur. | La base (SQL), le LLM écrit la requête |
| 📝 **Commentaire CODIR** | Réalisé vs M-1, N-1 et objectif, par région et catégorie, puis commentaire rédigé de 150 mots. Vérification automatique que chaque chiffre cité existe bien dans les données. | Python, le LLM rédige |

Chaque résultat s'exporte en **Excel** (graphique natif modifiable, formules, onglet de traçabilité avec le SQL),
**PowerPoint** (graphique natif modifiable), **PNG** et **CSV**.

> **Principe clé : le LLM ne calcule jamais un chiffre.** SQL et Python calculent, le LLM interprète et rédige.
> Un contrôle automatique signale tout chiffre du commentaire qui n'existe pas dans les données.

---

## Démarrage rapide

```bash
git clone https://github.com/<vous>/data-copilot.git
cd data-copilot
python -m venv .venv && source .venv/bin/activate      # Windows : .venv\Scripts\activate
pip install -r requirements.txt
python data/generate_data.py                            # crée data/copilot.db
cp .env.example .env                                    # puis choisissez le fournisseur LLM
streamlit run app.py
```

Sans clé API, l'application tourne en mode **mock** (réponses de démonstration) : pratique pour tester l'interface.

## Choisir le LLM

Une seule ligne dans `.env` :

```
LLM_PROVIDER=groq      # groq | claude | openai | mock
GROQ_API_KEY=...
```

- **Groq** : gratuit avec quotas, idéal pendant le développement.
- **Claude / OpenAI** : plus fiables sur les jointures complexes, à utiliser pour la démo.

Le choix se fait aussi en direct dans la barre latérale de l'application.

## Architecture

```
data-copilot/
├── app.py                    # interface Streamlit (3 onglets)
├── config/dictionnaire.yaml  # base fictive : tables, colonnes, jointures, KPI officiels, règles métier
├── config/olist.yaml         # base Olist : même structure, aucune ligne de code dédiée
├── data/generate_data.py     # base SQLite fictive + erreurs volontaires
├── data/build_olist.py       # construit la base Olist allégée à partir du zip Kaggle
├── data/olist.db.xz          # base Olist compressée (8,7 Mo), décompressée au premier lancement
├── src/
│   ├── llm.py                # couche multi-LLM (claude / openai / groq / mock)
│   ├── db.py                 # accès LECTURE SEULE + garde-fous SQL
│   ├── catalog.py            # dictionnaire de données, sélection des tables
│   ├── agent_kpi.py          # module 1 : boucle d'agent SQL
│   ├── quality.py            # module 2 : contrôles qualité pilotés par le dictionnaire
│   ├── commentary.py         # module 3 : faits calculés + rédaction + anti-hallucination
│   └── export.py             # Excel / PowerPoint / PNG / CSV
├── benchmark/                # comparaison des LLM sur 20 questions de référence
└── tests/                    # tests automatisés (sans clé API)
```

### Le dictionnaire de données (le cœur du projet)

`config/dictionnaire.yaml` décrit chaque table, ses colonnes, ses **clés étrangères** et ses règles
(`obligatoire`, `format: siret`, `min`, `doublons_flous`...). Il définit aussi **une seule fois** chaque KPI
(`marge = SUM(ca - cout)`...).

- L'agent KPI le lit pour savoir **quelles jointures faire** et **quelle formule utiliser**.
- Le module Qualité en déduit **automatiquement ses contrôles** : ajoutez `obligatoire: true` à une colonne
  et le contrôle existe.
- Au-delà de 8 tables, l'agent sélectionne d'abord les tables utiles à la question, puis ajoute
  les tables reliées par clé étrangère.

**Brancher vos propres données** : ajoutez un fichier YAML dans `config/` avec un bloc `source:` (nom affiché,
chemin de la base, devise) et la description de vos tables. La nouvelle base apparaît dans la liste
« Source de données ». **Aucune ligne de code à modifier** : c'est exactement ainsi qu'Olist a été ajoutée
(`config/olist.yaml`).

Ce qu'un dictionnaire peut déclarer, en plus des tables et des KPI :

| Bloc | Rôle |
|---|---|
| `source:` | nom affiché, base SQLite (`base`), archive compressée ou script de génération, devise, licence |
| `table_faits:`, `date_transactions:` | table et colonne de date des transactions (fiches jamais utilisées, mois incomplets) |
| `controles_sql:` | contrôles qualité métier écrits en SQL (ex. « commande livrée sans date de livraison ») |
| `codir:` | requête qui donne le CA par mois, « région » et « catégorie » pour le commentaire CODIR, objectifs facultatifs |
| `kpi.<nom>.definition`, `reperes` | définition affichée sous chaque réponse dont la requête utilise les colonnes `reperes` (on sait toujours quel CA a été calculé) |
| `ambiguites:` | mots qui rendent une question ambiguë (ex. « CA » sans « facturé » ni « encaissé ») : la lecture retenue et les autres lectures possibles s'affichent sous la réponse |
| `kpi.<nom>.motif` | variante de `reperes` : expression régulière sur le SQL (ex. alias « panier ») |
| `dates_reference:` | phrase affichée quand la requête date ou filtre par cette colonne (achat, validation du paiement, livraison) |
| `annees_incompletes:` | avertissement affiché quand une année partielle (Olist : 2018, janvier à août) est lue comme une année entière |
| `controles_requete:` | pièges repérés dans le SQL généré (`motif`, ou `tables_ensemble` pour un double comptage de jointure) : l'agent fait réécrire la requête, sinon la réponse est marquée « à prendre avec prudence » |
| `exemples_questions:` | questions proposées dans l'onglet Copilote KPI |

Si la source n'a ni coût de revient ni objectifs (cas d'Olist), la marge et l'atteinte de l'objectif
s'affichent « n.d. » et le commentaire n'en parle pas.

### La boucle d'agent (sans framework)

1. Le LLM reçoit le schéma, les KPI officiels et les règles métier.
2. Il répond en JSON : `{"action": "sql", "requete": "..."}` ou `{"action": "final", "reponse": "...", "graphique": {...}}`.
3. La requête s'exécute en **lecture seule** (SQLite `mode=ro` + filtre : SELECT uniquement, une requête à la fois).
4. En cas d'erreur, le message d'erreur est renvoyé au LLM qui corrige sa requête (3 essais maximum).
5. Le graphique proposé est vérifié par rapport aux colonnes réellement obtenues.
6. Le résultat est trié en Python, qui calcule aussi les rangs, écarts, parts, total, minimum et maximum
   (`src/faits_kpi.py`). Le LLM recopie ce classement, il n'en établit jamais un lui-même.
7. La réponse rédigée est contrôlée : chaque chiffre et chaque classement cité (« en tête », « suivi de »,
   « 2e », « le plus bas »…) doit correspondre aux données. En cas d'erreur, le LLM est relancé une fois avec
   la liste des erreurs ; si elle persiste, l'application affiche un avertissement.
8. « Les N derniers mois » = N mois calendaires complets. Si une série mensuelle commence ou finit par un mois
   incomplet (fenêtre au jour près, données arrêtées en cours de mois, valeur anormalement basse), le LLM doit
   réécrire sa requête ; à défaut, le mois est écarté et l'application le signale.

## Comparer les LLM

```bash
# un seul modèle (celui du .env)
python -m benchmark.run_benchmark --providers groq
# plusieurs modèles Groq, avec une pause pour rester dans le quota gratuit
python -m benchmark.run_benchmark --providers groq --pause 10 --modeles openai/gpt-oss-120b openai/gpt-oss-20b
# plusieurs fournisseurs (une clé API par fournisseur)
python -m benchmark.run_benchmark --providers groq claude openai
```

Le script pose les 20 questions de `benchmark/questions.yaml` et compare chaque résultat à une requête
de référence écrite à la main. Il mesure le taux de bonnes réponses, le nombre d'essais SQL, le temps
et les tokens. Les erreurs d'API (quota dépassé, clé invalide) sont comptées à part, car elles ne disent
rien de la qualité du modèle. Le détail est enregistré en CSV et le tableau ci-dessous est affiché,
prêt à coller.

| Fournisseur | Modèle | Bonnes réponses | Essais SQL moyens | Secondes / question | Erreurs d'API |
|---|---|---|---|---|---|
| groq | `openai/gpt-oss-120b` | 20/20 (100%) | 1.00 | 12.4 | 0 |
| groq | `openai/gpt-oss-20b` | 16/20 (80%) | 0.90 | 16.1 | 0 |

*Mesuré le 5 décembre 2026 sur la base fictive, offre gratuite de Groq, avec `--pause 10`. Avant les
améliorations ci-dessous, `openai/gpt-oss-120b` obtenait 17/20.*

**Ce qui améliore la fiabilité** (mesuré avec ce banc de test) :
- des **exemples de requêtes correctes** (few-shot) dans le dictionnaire (`exemples_sql`), qui montrent
  au LLM des gabarits (top N, taux d'atteinte, période entre deux dates, part du total). Ils sont
  volontairement différents des questions du banc de test, un test le vérifie ;
- la **période couverte par les données** rappelée dans le prompt (`periode_sql`), pour que le modèle
  n'affirme pas « pas de données » sur une date qu'il croit future ;
- une **relance** si le modèle conclut sans avoir interrogé la base ;
- de **nouvelles tentatives automatiques** quand le quota par minute de l'API est dépassé (`LLM_MAX_RETRIES`).

## Tests

```bash
pytest -q
```

Ces tests couvrent les garde-fous SQL, la détection des erreurs injectées, la boucle d'agent, le contrôle
anti-hallucination et l'ouverture des exports.

## Mise en ligne (Streamlit Community Cloud)

1. Publiez le dépôt sur GitHub (le fichier `.env` est exclu par `.gitignore`).
2. Sur share.streamlit.io, créez l'application à partir de `app.py`.
3. Ajoutez vos clés dans **Settings → Secrets** (`LLM_PROVIDER`, `GROQ_API_KEY`...), jamais dans le code.
4. `MAX_QUESTIONS_PAR_SESSION` limite le nombre de questions par visiteur, pour protéger votre facture API.

> Si `data/copilot.db` n'existe pas, l'application la génère automatiquement au premier lancement.
> De même, `data/olist.db` est décompressée à partir de `data/olist.db.xz` la première fois qu'on choisit Olist.

## Données

### Base fictive (par défaut)

Toutes ces données sont **fictives**, générées par `data/generate_data.py` : 16 000 lignes de ventes
(janvier 2024 à septembre 2026), 434 clients, 15 groupes, 32 produits et des objectifs mensuels par région.
Des erreurs ont été introduites volontairement : 14 quasi-doublons, 18 SIRET invalides, des e-mails
manquants ou mal formés, 25 ventes orphelines, 9 quantités négatives et des rattachements à des groupes inexistants.

### Olist (données réelles)

- **Source** : [Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce),
  publié sur Kaggle par Olist.
- **Licence** : [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) (attribution, usage non
  commercial, partage dans les mêmes conditions). La base dérivée `data/olist.db.xz` est diffusée sous la même licence.
- **Contenu** : 99 092 commandes de janvier 2017 à août 2018, 112 279 articles, 103 520 paiements, 98 879 avis,
  32 787 produits, 3 068 vendeurs. Montants en réais (R$).

Les données ne sont **pas nettoyées** : le module Qualité trouve les anomalies réelles du dataset
(610 produits sans catégorie, 776 identifiants d'avis en double, 739 commandes sans article,
8 commandes livrées sans date de livraison, etc.).

**Reconstruire la base** (facultatif, elle est déjà dans le dépôt) :

1. Téléchargez le zip sur la page Kaggle ci-dessus (bouton *Download*, compte gratuit).
2. Lancez :

```bash
python data/build_olist.py chemin/vers/archive.zip
```

Le script produit `data/olist.db` et sa version compressée `data/olist.db.xz`. Pour rester léger
(GitHub, Streamlit Cloud), il garde les mois complets de janvier 2017 à août 2018, remplace les identifiants
de 32 caractères par des numéros (attribués dans un ordre fixe, donc le résultat est toujours le même),
réduit les dates au jour sauf l'heure d'achat, et laisse de côté la géolocalisation et le texte des avis.
Il ajoute la traduction anglaise des catégories et la macro-région (IBGE) des clients et des vendeurs.

---

*Projet réalisé par Thierry Mouenda, Data Analyst. Il prolonge mon expérience terrain : migration et fiabilisation
d'une base clients vers Sage X3, dashboards Power BI alimentés par Salesforce, KPI présentés en comité de direction.*

