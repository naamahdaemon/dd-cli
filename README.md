# ddog — rechercher dans Datadog depuis le terminal

`ddog` interroge l’API Datadog v2 en lecture. Il permet de rechercher et d’exporter des logs et des spans APM indexés, de retrouver les spans associés à une trace et d’analyser leurs relations.

## Installation

Installez Python 3.9 ou plus récent. La CLI utilise la bibliothèque standard de Python. Depuis le dossier contenant `dd.py`, vérifiez le lancement avec la commande adaptée à votre terminal.

**Bash (Linux, WSL, Cygwin)**

```bash
python3 --version
./ddog --help
```

Le lanceur Bash cherche `python3`, `python`, puis `py`. La variable facultative `DD_PYTHON` permet de lui indiquer un autre interpréteur.

**Windows (PowerShell)**

```powershell
py -3 --version
py -3 .\dd.py --help
```

Le lanceur `.\dd.ps1 --help` est également disponible si votre politique PowerShell permet l’exécution de scripts. Si Python est disponible sous le nom `python`, vous pouvez utiliser `python .\dd.py --help`.

## Initialisation et configuration

La CLI lit sa configuration dans les variables d’environnement. Aucun fichier de configuration ou de schéma n’est requis. Préparez une clé API et une clé d’application pour l’organisation Datadog à consulter. La clé d’application doit disposer des droits de lecture nécessaires aux recherches de logs ou de spans que vous lancez.

| Variable | Usage |
| --- | --- |
| `DD_API_KEY` | Clé API Datadog, requise pour les recherches. |
| `DD_APP_KEY` | Clé d’application Datadog, requise pour les recherches. `DD_APPLICATION_KEY` est également acceptée. |
| `DD_SITE` | Site Datadog facultatif. La valeur par défaut est `eu` (`datadoghq.eu`). L’option globale `--site`, avant la sous-commande, est prioritaire. |

Choisissez le site de votre organisation. Les alias pris en charge sont `eu`, `us1`, `us2`, `us3`, `us5`, `ap1`, `ap2` et `uk1`. Utilisez uniquement un site de confiance, car la CLI lui transmet les clés.

**Bash**

```bash
read -r -s -p 'Clé API Datadog : ' DD_API_KEY; printf '\n'
read -r -s -p 'Clé d’application Datadog : ' DD_APP_KEY; printf '\n'
export DD_API_KEY DD_APP_KEY
export DD_SITE=eu

./ddog logs '*' --last 15m --limit 5
```

**PowerShell 7.2 ou plus récent**

```powershell
$env:DD_API_KEY = Read-Host -MaskInput 'Clé API Datadog'
$env:DD_APP_KEY = Read-Host -MaskInput 'Clé d’application Datadog'
$env:DD_SITE = 'eu'

py -3 .\dd.py logs '*' --last 15m --limit 5
```

Ces variables s’appliquent à la session du terminal en cours. Une recherche peut renvoyer zéro résultat si aucun événement ne correspond à la période. En cas d’erreur HTTP 401 ou 403, vérifiez le site, les deux clés et les droits associés.

## Commandes

| Commande | Fonction |
| --- | --- |
| `logs FILTRE` | Rechercher des événements de logs. |
| `spans FILTRE` | Rechercher des spans APM indexés. |
| `trace ID` | Retrouver les spans indexés associés à un identifiant de trace. |
| `correlate --parent FILTRE --child FILTRE` | Rechercher des relations entre spans indexés. |
| `inspect --output FICHIER` | Échantillonner les services, opérations et chemins d’attributs. |

```bash
./ddog spans 'service:checkout' --last 1h --json
./ddog trace 'IDENTIFIANT_DE_TRACE' --last 24h
./ddog correlate --parent 'service:frontend' --child 'service:checkout' --last 1h
./ddog inspect --services 'checkout*' --last 1h --output schema.json
```

`logs`, `spans`, `trace` et `correlate` acceptent `--json` pour écrire sur la sortie standard, `--json FICHIER` pour exporter le JSON et `--csv FICHIER` pour produire un CSV synthétique. Utilisez `./ddog <commande> --help` pour consulter les options de pagination, de limites ou de reprise. Les résultats APM dépendent de l’indexation et peuvent ne couvrir qu’une partie de la trace.

## Fichiers du projet et données locales

- `dd.py` contient le moteur Python, et `ddog` et `dd.ps1` sont les lanceurs.
- `test_dd.py` et `test_v4.py` contiennent les tests locaux. Lancez-les avec `python -B -m unittest discover -v` ou `py -3 -B -m unittest discover -v` sous Windows.
- Gardez les clés, les exports, les rapports d’inspection, les checkpoints et le cache `.ddog-cache/` dans votre environnement local. Les rapports d’inspection peuvent révéler des noms de services ou d’opérations. Le cache et les checkpoints peuvent contenir des données de télémétrie brutes. Désactivez le cache de corrélation avec `--cache-ttl 0`.
