# latidos

Detector contínuo de latidos e uivos com câmera TP-Link Tapo TC70 (RTSP) e YAMNet
em TFLite/LiteRT, empacotado em Docker Compose. Diferencia, como primeira
aproximação, latidos fortes/próximos de fracos/distantes combinando a classe
do classificador com intensidade e contraste contra o ruído de fundo.

O documento central é o [plano de implementação](docs/Plano%20de%20implementação%20-%20detector%20TC70.md),
com arquitetura, decisões, resultados medidos etapa por etapa e pendências
de calibração (Etapa 8).

## Estrutura

```
app/            código da aplicação (main, audio, model, loudness, events, notifiers, config, dashboard)
models/         yamnet.tflite + mapa de classes + checksums (SHA-256)
tests/          testes unitários/integração e scripts de validação
docs/           plano de implementação e guia de alarmes ntfy
ntfy/           configuração do servidor ntfy auto-hospedado (server.yml)
systemd/        unidade opcional para subir o compose no boot
Dockerfile.dell imagem de produção (python 3.11 + tflite-runtime, compatível com CPUs sem SSE4)
Dockerfile      variante com ai-edge-litert para hardware moderno
docker-compose.yml
```

## Subir o serviço (alvo: servidor Dell/srv2)

```bash
git clone https://github.com/gadolf66/latidos.git && cd latidos
cp .env.example .env   # preencher RTSP_URL (e NTFY_* quando calibrado)
chmod 600 .env
docker compose build
docker compose up -d
docker compose logs -f detector
docker compose ps      # status + healthcheck
```

## Painel diário

Gera um HTML interativo e autônomo, sem dependências externas, com mapa de calor
de episódios e probabilidade máxima de uivo, linha do tempo sincronizada,
tooltips e zoom. O filtro usa o segundo timestamp (horário local) de cada linha;
a data padrão é ontem no fuso local da máquina.

```bash
python3 -m app.dashboard --log latidos-detector-1.log --data 2026-12-08
# ou escolha o destino:
python3 -m app.dashboard --log latidos-detector-1.log --data 2026-12-08 \
  --saida painel-2026-12-08.html
```

A saída contém somente os dados agregados, sem copiar endereços RTSP ou outras
linhas do log. No mapa, blocos sem monitoramento são distinguíveis de blocos
monitorados sem episódios. Na linha do tempo, preenchimento e anel representam
`bark_max` e `howl_max`, respectivamente; probabilidade de uivo não é apresentada
como confirmação independente de uivo.

## Rodar os testes (em container)

```bash
bash tests/rodar_testes.sh          # unitários + integração (HTTP local, WAVs rotulados)
bash tests/rodar_validacao.sh       # inspeciona o modelo e pontua os WAVs rotulados
```

Validação ao vivo com a câmera (precisa de `~/.config/latidos/camera.env`
com RTSP_USER/RTSP_PASSWORD e acesso à rede da câmera):

```bash
CAPTURE_SECONDS=30 bash tests/rodar_captura_real.sh
```

## Trabalhando remotamente (outra máquina, outra rede)

O detector de produção roda no `srv2` (rede local da câmera). Duas opções:

1. **Rodar os testes no próprio srv2 via SSH** — recomendada: nada a
   instalar, e o srv2 já alcança a câmera:

   ```bash
   ssh <usuario>@srv2
   cd <repositorio> && git pull
   IMAGE=latidos-detector:local bash tests/rodar_testes.sh
   ```

   (o `IMAGE=` alinha a tag da imagem com a do `docker compose`; os scripts
   usam `latidos-detector:etapa3` por padrão)

2. **Na máquina remota com VPN** para a rede da câmera — `git clone`,
   copiar `camera.env` e build local, como na seção acima.

**Sessões simultâneas da câmera:** o serviço de produção já mantém uma
sessão RTSP; um teste ao vivo abre uma segunda. A TC70 costuma permitir
2–3 clientes — se um teste falhar na conexão, tente após parar o container
(`docker compose stop detector`) ou aguarde.

## Alarmes via ntfy auto-hospedado

O Compose inclui o serviço `ntfy`, publicado somente em `192.168.1.5:2586` e
exposto ao Android por um Cloudflare Tunnel já existente. O detector publica
internamente em `http://ntfy.:80/alertas-caes` (o ponto final força o DNS
interno do Docker) com autenticação Bearer e tags distintas para latido
(`dog`), uivo (`wolf`) e evento misto (`dog,wolf`).

Antes de ativar, siga o passo a passo em [docs/alarme-ntfy.md](docs/alarme-ntfy.md):
confira o hostname `ntfy.nosotros.ong.br` em `ntfy/server.yml`,
configure o Public Hostname no túnel existente, crie os usuários/ACLs e o token
do detector (`ntfy token add`), e preencha no `.env` local:

```dotenv
NOTIFIER=ntfy
NTFY_TOPIC=alertas-caes
NTFY_TOKEN=tk_SEU_TOKEN_LOCAL
```

## Segredos

- `.env` (RTSP_URL, NTFY_TOKEN) e `~/.config/latidos/camera.env` **não são
  versionados**; mantenha permissão 600. Os diretórios `ntfy/data/` e
  `ntfy/cache/` também são ignorados pelo git.
- No ntfy auto-hospedado, o acesso anônimo é negado (`deny-all`): o detector
  usa token `write-only` e cada celular usa um usuário `read-only`.
- Logs nunca exibem credenciais da URL RTSP (mascaramento em `app/config.py`),
  o token ntfy ou o tópico integral.

## Estado atual

Serviço em produção no srv2 com notificações **ativas** (`NOTIFIER=ntfy`),
validadas de ponta a ponta no Android (app ntfy do F-Droid, WebSockets e
bateria sem restrições) via Cloudflare Tunnel externamente e SWAG na rede
local. A calibração dos limiares (Etapa 8 do plano) continua em andamento com
os alertas habilitados. Limites iniciais do compose (`cpus: "1.5"`,
`mem_limit: 384m`) devem ser revalidados após o teste de operação prolongada
(72 h, plano §9).
