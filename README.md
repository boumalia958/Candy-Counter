# Candy Counter

L'assistant d'une boutique de bonbons, en **deux modes commutables** qui partagent le même socle,
la même UI et les mêmes garde-fous :

| | Mode `workflow` | Mode `agentic` |
|---|---|---|
| Qui enchaîne les étapes ? | **Le code** | **Le modèle** (borné à 8 itérations) |
| Rôle du modèle | classer, extraire des paramètres, rédiger | choisir les outils, enchaîner, rédiger |
| Outils / validation / garde-fous | identiques (une seule implémentation) | identiques |

> **Le modèle propose, le code décide.** Aucun prix, stock, disponibilité ou confirmation ne sort
> du LLM : tout vient du code. Aucun chemin du code ne permet au modèle de déclencher
> `confirm_booking`.

## Lancer

Prérequis : [uv](https://docs.astral.sh/uv/) (installe Python 3.12) et une clé Azure OpenAI (ou Anthropic en alternative).

```bash
cd candy-counter
cp .env.example .env          # puis renseigner AZURE_OPENAI_ENDPOINT et AZURE_OPENAI_API_KEY (LLM_PROVIDER=anthropic + ANTHROPIC_API_KEY pour Anthropic ; le .env n'est jamais commité)
uv sync
uv run uvicorn app.main:app --reload
```

Ouvrir <http://localhost:8000>. Au premier lancement, `curated_catalog.json` et `bookings.json`
sont copiés depuis `assets/` (copie des données du module 3.1) vers `data/` (jamais écrasés ensuite ;
supprimez `data/*.json` pour repartir des données d'origine).

Modèle : `claude-sonnet-5-5` (surchargeable avec `CANDY_MODEL` dans `.env`).

## Basculer de mode

Le sélecteur **Workflow / Agentic** est en haut de la page, visible en permanence. Le mode est
envoyé à chaque message : on peut basculer en pleine conversation, l'historique, le panier et le
récapitulatif de retrait sont conservés (l'historique d'un tour agentic est rendu en texte pour les
appels du workflow). Le panneau **Trace du dernier tour** (en bas) montre ce qui s'est passé :
appels LLM, outils, garde-fous déclenchés.

## Où lire les traces

- Dans l'UI : panneau repliable « Trace du dernier tour » (ou `GET /trace?session_id=…&turn=N`).
- Sur disque : `traces/<session_id>.jsonl`, **une ligne JSON par événement** (`input_guard`,
  `llm_call`, `tool_call`, `action_guard`, `output_guard`, `final_response`, `ui_action`, `error`,
  `limit_reached`) avec horodatage, mode, tour, itération, arguments, résultat compact, latence et
  tokens. Les deux modes émettent les mêmes types d'événements, donc on peut les confronter :

```bash
# nombre d'appels LLM par tour et par mode
jq -s 'map(select(.type=="llm_call")) | group_by([.mode,.turn]) | map({mode:.[0].mode, turn:.[0].turn, llm_calls:length})' traces/*.jsonl
```

## Architecture

```
Frontend → API FastAPI → Garde-fou ENTRÉE → Historique → Orchestrateur → Garde-fou SORTIE → Historique → Frontend
                                                         ├─ workflow.py  (le code enchaîne)
                                                         └─ agentic.py   (le modèle enchaîne)
```

Tout sauf l'orchestrateur est partagé : `app/chat.py` (pipeline), `app/session.py`,
`app/prompts/system.md` (persona + few-shot), `app/tools/` (couche outils), `app/guards/`,
`app/tracing.py`, `app/llm.py`, `web/`.

### Couche outils (`app/tools/`, Python pur)

| Outil | Effet | Exposé au modèle (agentic) |
|---|---|---|
| `search_catalog` (catégorie, prix max, allergènes exclus, texte) | lecture | oui |
| `get_product` | lecture | oui |
| `check_availability` (produit, quantité, date) | lecture | oui |
| `add_to_cart` | session | oui |
| `remove_from_cart` *(ajout au brief, pour le changement d'avis)* | session | oui |
| `propose_pickup` (date) | session : récapitulatif en attente | oui |
| `confirm_booking` | **écrit** `bookings.json`, décrémente le stock, **revalide tout** | **jamais** — uniquement `POST /confirm` (clic) |

Toute exécution passe par `registry.execute` = **garde-fou ACTION** (point `V`) puis handler :
liste blanche → schéma Pydantic (`extra="forbid"`) → règles métier. En agentic, un refus revient au
modèle comme `tool_result` en erreur (il peut corriger) ; en workflow, le code l'intègre aux faits
de la rédaction.

### Règles métier (une seule implémentation : `app/tools/pickup.py`)

- produit existant, `pickup_available`, quantité ≥ 1 et ≤ stock (cumul avec le panier) ;
- date ISO valide, non passée, au plus 14 jours dans le futur ;
- **jour de lot** *(hypothèse validée, absente du brief)* : le retrait n'est possible que le jour de lot
  du produit (`made_on` ; Nième jour du mois pour `monthly_rule`) ou le lendemain
  (`pickup_window_days`). Un produit `paused` n'a aucun jour de lot ;
- `confirm_booking` est **idempotent** (un double clic ne crée qu'une réservation) et revalide
  stock et date au moment de l'écriture.

### Allergènes

Filtrage **en code uniquement**. « Fruits à coque » exclut aussi les arachides (prudence). Un
allergène non reconnu est **refusé**, jamais ignoré en silence. Un produit dont les listes `allergens`
**et** `traces` sont vides, ou dont `allergen_data_available` est faux, est « *information non
disponible* » : jamais présenté comme « sans allergène », et écarté dès qu'une exclusion est demandée.

### Garde-fous

- **Entrée** (`guards/input.py`) : 2000 caractères max, injections de prompt et hors-périmètre
  évident. Refus poli, **message jamais enregistré** dans l'historique.
- **Action** (`guards/action.py`) : voir ci-dessus.
- **Sortie** (`guards/output.py`) : produits cités ⊆ résultats d'outils du tour (+ panier,
  récapitulatif, ou nommés par le shopper) ; montants en € issus des données ; aucune réservation /
  ajout / numéro de commande annoncé sans avoir eu lieu. Si incohérent : **une régénération** avec le
  problème signalé, sinon réponse de repli écrite en dur. Chaque déclenchement est tracé.

## Tests

```bash
uv run pytest        # 162 tests, aucun appel réseau
uv run ruff check .
```

- `test_tools.py` : couche outils et validation métier **sans LLM** (stock, `pickup_available`,
  date passée / trop lointaine / invalide, produit inexistant, quantité nulle ou négative, allergènes,
  lots mensuels, `confirm_booking` idempotent et revalidé).
- `test_guards.py` : garde-fous entrée et sortie, cas nominaux et limites.
- `test_journeys.py` : **mêmes parcours rejoués sur les deux modes** avec un client LLM simulé
  (recherche, exclusion d'allergène, rupture, date invalide, hors-sujet, changement d'avis, et le
  parcours « fruité sans arachides, retrait vendredi » jusqu'au clic et à l'`order_id`).
- `test_pipeline.py` : garde-fous en situation, historique, limite d'itérations, le modèle ne peut pas
  confirmer, traces comparables.
- `test_llm_wire.py` : couche LLM contre le **vrai SDK** avec transport HTTP simulé (forme de requête,
  caching, refus, sortie structurée).
- `test_api.py` : API de bout en bout et copie des données au premier lancement.

## Notes

- **Windows** : le SDK `anthropic` a des noms de fichiers très longs ; le dossier du projet doit rester
  court (le `.venv` doit tenir sous la limite de 260 caractères de Windows). C'est pourquoi le projet est
  à la racine du dépôt, pas sous `modules/…/exercise/…`.
- `docs/architecture.html` est l'esquisse d'architecture initiale ; ce README fait foi pour le contrat final.
- Pas de `fallbacks` serveur (`server-side-fallback`) en cas de refus de sécurité du modèle : un refus
  donne une réponse de repli. À ajouter si besoin.
