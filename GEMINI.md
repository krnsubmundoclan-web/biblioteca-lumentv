# Regras de Contexto — Biblioteca de Informações LumenTV

Este projeto gera e atualiza automaticamente uma base gratuita de metadados (filmes, séries, episódios, regras de classificação e jogos ao vivo) em JSONs leves e divididos em shards para consumo pelo app **Lumen TV**, sem depender da API paga do TMDB.

## Regras Obrigatórias

1. **Apenas Biblioteca Padrão (Python 3.11+):**
   - Não usar dependências externas (`pip install`) nos scripts em `scripts/`. Utilizar apenas módulos da stdlib (`urllib.request`, `urllib.parse`, `gzip`, `io`, `json`, `os`, `time`, `datetime`, `re`, `html`, `tempfile`, `pathlib`, `unicodedata`, `concurrent.futures`, `sys`).

2. **Privacidade Total (Modo Público por Padrão):**
   - Nunca gravar `XTREAM_URL`, `XTREAM_USER`, `XTREAM_PASS`, `TRAKT_CLIENT_ID` ou `FANART_API_KEY` no código, workflows ou arquivos JSON.
   - Com `PUBLIC_METADATA_ONLY=true` (padrão), nenhum arquivo em `data/` deve conter `videoUrl`, `streamUrl`, URLs de servidor IPTV ou credenciais — apenas metadados públicos indexados pela chave normalizada (`titleKey` / `key`).
   - Imagens só entram nos JSONs se passarem por `common.is_safe_public_image_url`.

3. **Sharding e Escala:**
   - Filmes e séries são gravados por bucket alfanumérico (`a`..`z`, `0_9`) em `data/filmes/` e `data/series/`, mantendo `data/series_index.json` sem episódios e `data/manifest.json` como índice mestre.

4. **Enriquecimento em Cascata e Cache:**
   - **IMDb Non-Commercial Datasets** (`datasets.imdbws.com`) em streaming via `scripts/sync_imdb.py` para classificação em lote (tipo, ano, gêneros, nota IMDb, `imdbId`).
   - **TVmaze** (episódios + frames), **Jikan/MyAnimeList** (animes), **Trakt** (`TRAKT_CLIENT_ID`) e **Fanart.tv** (`FANART_API_KEY`) com limite incremental por ciclo (`MAX_EXTERNAL_LOOKUPS`) e reaproveitamento dos shards já salvos.

5. **Preservação em Falhas:**
   - Toda gravação em `data/` usa `common.atomic_write_json`. Falhas temporárias de rede ou API não podem apagar nem corromper os shards existentes.

6. **Sinopses Sempre em Portugues:**
   - `scripts/sinopses_pt.py` roda depois do `sync_vod.py`. Texto so com a historia: sem elenco, ano ou direcao.
   - `data/sinopses_pt.json` (escritas a mao, por `imdbId`) tem prioridade; `""` deixa o titulo sem texto quando a fonte ligou o filme errado.
   - Unica excecao a regra 1: este passo usa `torch` e `transformers` para rodar o tradutor aberto dentro do Action.
