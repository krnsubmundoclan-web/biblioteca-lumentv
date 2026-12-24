# Biblioteca de Informações LumenTV

Repositório automatizado no GitHub (sugestão de nome do repositório no GitHub: **`biblioteca-lumentv`**) que funciona como uma **base própria gratuita de metadados** (alternativa aberta sem depender da API paga do TMDB), usando **GitHub Actions** e **Python 3.11+** (apenas biblioteca padrão).

## O que ela entrega ao Lumen TV

- **Filmes (`data/filmes/{letra}.json`):** títulos limpos, ano, gêneros reais mesclados, nota, `imdbId`, `platforms`, sinopse, poster e backdrop em arquivos leves divididos por inicial (`a.json`..`z.json`, `0_9.json`).
- **Séries e Episódios (`data/series_index.json` + `data/series/{letra}.json`):** índice leve para listagem/busca e arquivos separados por letra com temporadas, sinopse e frame individual de cada episódio.
- **Originais por Plataforma (`data/originais.json`):** seções dedicadas (`Original Netflix`, `Original Apple TV+`, `Original Prime Video`, `Original Disney+`, `Original Max`, `Original Paramount+`, `Original Globoplay`, `Original Crunchyroll`) cruzando filmes e séries.
- **Em Alta (`data/em_alta.json`):** ranking de destaques do catálogo (`Cinemeta Top`).
- **Jogos ao Vivo e Esportes (`data/esportes_aovivo.json`):** placares ao vivo, jogos de hoje, agenda dos próximos 3 dias (`upcomingNextDays`), resultados recentes (`recentResults`) e grade esportiva na TV (`liveSportsOnTv`) via **ESPN** (Brasileirão A/B, Copa do Brasil, Libertadores, Sul-Americana, Champions, Europa League, Premier League, La Liga, Serie A Itália, Bundesliga, Ligue 1, Portugal, Argentina, MLS, NBA, NFL, NHL, F1, UFC, ATP) + emissoras sugeridas (`Premiere`, `SporTV`, `ESPN`, `CazéTV`, `Max`, `Paramount`, `Amazon Prime`, `Disney`, `Combate`, `Canal Goat`, `Xsports`, etc.).
- **Grade Completa de TV ao Vivo / EPG (`data/programacao_tv.json` e `data/programacao_agora.json`):** programação em tempo real ("Agora e A Seguir") e grade de 38 horas de mais de 350 canais brasileiros (Globo, SBT, Record, Band, SporTV, Premiere, ESPN, Telecine, HBO, TNT, Warner, Discovery, CazéTV, etc.) agregada de `vinnyoliveira/epg-br`, `limaalef/BrazilTVEPG`, `epgshare01`, `JulioCesarXY/EPG-Plex-Brazil` e logos do `iptv-org`.
- **Listas IPTV Gratuitas BR (`data/lista_gratuita_br.m3u`, `data/lista_gratuita_abertos.m3u`, `data/lista_gratuita_pluto.m3u`):** listas curadas e validadas ao vivo a cada 4 horas (juntando `cattv-playlist`, `Free-TV/IPTV`, `iptv-org BR` e API da Pluto TV BR), removendo canais offline/geo-bloqueados e mantendo até 2 links por canal para fallback automático.
- **Regras de Classificação (`data/classificacao_regras.json`):** regras públicas para corrigir canais ao vivo (`( Alter )`, Animes 24h, Doramas 24h, PPV esportivos, `SBT Humor/Novelas`, etc.).
- **Índice Mestre (`data/manifest.json`):** resumo atualizado de todos os arquivos gerados.

> **Privacidade garantida:** com `PUBLIC_METADATA_ONLY=true` (padrão), **nenhuma URL de lista IPTV, usuário ou senha é gravada nos arquivos JSON**. O Lumen TV lê a lista privada direto no aparelho do usuário e consulta a Biblioteca apenas para pegar sinopses, gêneros, imagens, episódios e placares esportivos.

---

## Estrutura do Projeto

```text
.
├── .github/
│   └── workflows/
│       ├── atualizar_vod.yml        # Roda a cada 6 horas + manual (IMDb + TVmaze/Jikan/Trakt/Fanart)
│       ├── atualizar_esportes.yml   # Roda a cada 30 min + manual (ESPN + grade EPG)
│       └── atualizar_lista_gratuita.yml # Roda a cada 4 horas + manual (canais abertos + Pluto BR testados)
├── scripts/
│   ├── common.py                    # Utilitários HTTP, sanitização, normalização de chaves e escrita atômica
│   ├── sync_imdb.py                 # Leitor em streaming do dataset do IMDb
│   ├── sync_open_meta.py            # Wikidata, Wikipedia PT e TVmaze
│   ├── sync_cinemeta.py             # Coletor paralelo Cinemeta (artwork + episodios)
│   ├── sync_extras.py               # Em Alta, AniList, reviews PT-BR (Filmow/Wiki) e TMDB/Trakt opcional
│   ├── sync_originais.py            # Classificação exata v2 (originais + famosos + logos por plataforma)
│   ├── sync_vod.py                  # Consolidação e enriquecimento em shards (filmes e séries)
│   ├── sinopses_pt.py               # Tradução incremental para português (Helsinki-NLP)
│   ├── sync_epg.py                  # Agregador EPG BR (epg-br, BrazilTVEPG, epgshare01, iptv-org)
│   ├── sync_lista_gratuita.py       # Curador e validador ao vivo de listas IPTV gratuitas BR
│   └── sync_esportes.py             # Coletor ESPN multi-ligas + grade esportiva na TV
├── data/
│   ├── manifest.json                # Índice mestre da Biblioteca
│   ├── originais.json               # Seções Original Netflix, Apple TV+, Prime Video, etc.
│   ├── em_alta.json                 # Destaques em alta no catálogo
│   ├── programacao_tv.json          # Grade EPG completa de canais ao vivo BR (38h)
│   ├── programacao_agora.json       # Snapshot leve "Agora e A Seguir" dos canais BR
│   ├── lista_gratuita_br.m3u        # Lista gratuita completa BR (Abertos + Pluto, testada)
│   ├── lista_gratuita_abertos.m3u   # Lista gratuita focada em canais abertos/notícias/variedades BR
│   ├── lista_gratuita_pluto.m3u     # Lista gratuita oficial Pluto TV BR
│   ├── lista_gratuita_br.json       # Índice JSON dos canais gratuitos validados
│   ├── classificacao_regras.json    # Regras públicas de organização para o app
│   ├── series_index.json            # Índice leve de séries (sem episódios)
│   ├── filmes/                      # Shards de filmes (0_9.json, a.json..z.json)
│   ├── series/                      # Shards de séries com episódios (0_9.json, a.json..z.json)
│   └── esportes_aovivo.json         # Jogos ao vivo e do dia
├── GEMINI.md
└── README.md
```

---

## Configuração no GitHub

### 1. Criar o repositório e enviar os arquivos
No GitHub, você pode criar o repositório com o nome **`biblioteca-lumentv`** (sem espaços/acentos, diferente do título de exibição) e enviar **apenas** o conteúdo desta pasta:

```powershell
cd "c:\Users\krnsu\OneDrive\Área de Trabalho\ATULIZEGUEST\CLOSER\biblioteca-lumentv"
git init -b main
git add .
git commit -m "feat: Biblioteca de Informacoes LumenTV"
git remote add origin https://github.com/SEU_USUARIO/biblioteca-lumentv.git
git push -u origin main
```

### 2. Configurar GitHub Secrets e Variáveis
Acesse **Settings → Secrets and variables → Actions**:

#### Secrets:
| Secret | Obrigatório | Descrição |
| :--- | :--- | :--- |
| `XTREAM_URL` | Sim (para `atualizar_vod.yml`) | URL base do servidor (sem `/` no final). Usada só em memória no Action para saber quais títulos catalogar. |
| `XTREAM_USER` | Sim (para `atualizar_vod.yml`) | Usuário Xtream. Nunca é gravado nos JSONs quando `PUBLIC_METADATA_ONLY=true`. |
| `XTREAM_PASS` | Sim (para `atualizar_vod.yml`) | Senha Xtream. Nunca é gravada nos JSONs quando `PUBLIC_METADATA_ONLY=true`. |
| `TMDB_API_KEY` | Opcional | API Key gratuita do TMDB (avaliações/comentários em `pt-BR`, sinopses e backdrops). |
| `TRAKT_CLIENT_ID` | Opcional | Client ID gratuito do Trakt (sinopses, comentários sem spoilers e IDs). |
| `FANART_API_KEY` | Opcional | Project Key gratuita do Fanart.tv (pôsteres e backdrops HD). |

#### Variables (aba *Variables*, opcionais):
| Variável | Padrão | Descrição |
| :--- | :--- | :--- |
| `PUBLIC_METADATA_ONLY` | `true` | `true` = nunca grava URLs/credenciais IPTV nos JSONs (seguro para consumo público). `false` = inclui URLs de stream (use apenas em repo privado). |
| `USE_IMDB_DATASET` | `true` | Baixa em lote os datasets diários do IMDb (`datasets.imdbws.com`) para preencher ano, gêneros, nota e `imdbId` sem limite de requisições. |
| `MAX_REVIEW_LOOKUPS` | `120` | Quantidade de títulos enriquecidos por rodada com comentários em PT-BR (Filmow + Wikipedia PT, sem chave). |
| `MAX_EXTERNAL_LOOKUPS` | `350` | Limite de consultas externas (TVmaze/Jikan/AniList/Trakt/Fanart/TMDB) por execução de 6h (`0` = sem limite). |

### 3. Permissões do GitHub Actions
Em **Settings → Actions → General → Workflow permissions**, habilite **Read and write permissions** para que os workflows possam commitar as atualizações em `data/`.

---

## Execução Local (Testes Manuais)

```powershell
# Teste de esportes (funciona sem nenhuma credencial):
python scripts/sync_esportes.py

# Teste completo de filmes e series (usando variaveis temporarias na sessao):
$env:XTREAM_URL = "http://seu-servidor:porta"
$env:XTREAM_USER = "seu_usuario"
$env:XTREAM_PASS = "sua_senha"
$env:PUBLIC_METADATA_ONLY = "true"
$env:MAX_EXTERNAL_LOOKUPS = "50"
python scripts/sync_vod.py
```
