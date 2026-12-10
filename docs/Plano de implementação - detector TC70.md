# Plano de implementação — Detector de latidos e uivos com TC70 e YAMNet

Data do planejamento: 2026-12-05

## 1. Objetivo

Implementar no Debian 13 com Docker Compose, um serviço contínuo que:

1. conecte-se ao fluxo RTSP da câmera TC70;
2. processe somente o áudio;
3. detecte latidos e uivos com YAMNet em LiteRT/TFLite;
4. diferencie, como primeira aproximação, sons fortes/próximos de sons fracos/distantes;
5. confirme eventos ao longo de várias análises;
6. envie notificações sem bloquear a captura de áudio;
7. recupere-se de falhas da câmera, da rede, do FFmpeg e do processo principal.

O objetivo da separação por intensidade é priorizar os latidos altos dos cães do usuário e reduzir alertas causados pelos latidos mais baixos e distantes dos cães do vizinho. Essa separação não constitui identificação individual dos animais e só poderá ser considerada confiável após calibração com gravações reais.

## 2. Contexto conhecido

- Câmera: TC70.
- Computador: Dell OptiPlex antigo, com Core 2 Duo ou Core 2 Quad.
- Sistema: Debian 13.
- Memória: 4 GB, compartilhada com outros serviços.
- Restrição: evitar decodificação e análise contínua de vídeo.
- Fluxo RTSP citado inicialmente: `rtsp://usuario:senha@IP_TC70:554/stream2`.
- O caminho `/stream2`, suas credenciais e a presença de áudio ainda precisam ser validados na câmera real.
- Canal de notificação inicial sugerido: ntfy. O código deve permitir substituí-lo por Telegram ou webhook.

Não presumir consumo inferior a 10% de CPU nem uma faixa específica de memória antes de medir no hardware real.

## 3. Decisões técnicas

- Executar com Docker Compose para isolar dependências e facilitar atualizações, aceitando o overhead de container no hardware limitado.
- Imagem base enxuta (ex.: `python:3.12-slim`) com FFmpeg instalado via apt; modelo e mapa de classes em volume, não baixados a cada inicialização.
- Credenciais fornecidas ao container via `env_file` com permissões restritas, nunca no Dockerfile nem no compose versionado.
- Limites de CPU e memória do container (`cpus`, `mem_limit`) definidos somente após medição no hardware real.
- Usar FFmpeg para captura, seleção da trilha de áudio, conversão para mono e reamostragem para 16 kHz.
- Produzir PCM assinado de 16 bits, little-endian (`s16le`).
- Usar `ai-edge-litert` como runtime principal. Utilizar `tflite-runtime` somente se sua compatibilidade for comprovada.
- Fixar as versões das dependências após a validação.
- Armazenar o modelo e o mapa de classes localmente; não baixar dependências ou modelo a cada inicialização.
- Manter credenciais e tokens fora do código-fonte, do Dockerfile e do compose versionado (usar `env_file` restrito ou variáveis de ambiente injetadas na execução).
- Logs pelo driver de logging do Docker (journald ou json-file com rotação) e reinício automático via política de restart do Compose.

## 4. Arquitetura

```text
TC70 / RTSP
    │
    ▼
FFmpeg ──► PCM mono, 16 kHz, signed 16-bit little-endian
    │
    ▼
Leitura robusta de blocos e buffer circular
    │
    ├──► Medições de intensidade no PCM preservado
    │       ├── RMS do evento
    │       ├── pico do evento
    │       ├── RMS do ruído de fundo
    │       └── contraste evento/fundo
    │
    ▼
Conversão int16 → float32 no intervalo [-1, +1]
    │
    ▼
YAMNet TFLite / LiteRT
    │
    ▼
Pontuações Bark e Howl
    │
    ▼
Combinação: classe + intensidade + contraste com o fundo
    │
    ▼
Confirmação temporal e máquina de estados
    │
    ├──► Registro no journald
    │
    └──► Fila limitada ──► ntfy/Telegram/webhook
```

O YAMNet original trabalha com áudio mono de 16 kHz e janelas de aproximadamente 0,96 segundo, com novas análises a cada 0,48 segundo quando utilizado com sobreposição. A implementação definitiva deve respeitar a assinatura do arquivo TFLite efetivamente escolhido.

Referências gerais:

- YAMNet: https://www.tensorflow.org/tutorials/audio/transfer_learning_audio
- LiteRT para Python: https://pypi.org/project/ai-edge-litert/

## 5. Regras importantes sobre os limiares

Os limiares de `Bark` e `Howl` são cortes sobre pontuações do classificador. Eles não representam volume, distância, frequência ou certeza estatisticamente calibrada.

Não usar apenas um limiar mais alto de `Bark` para tentar excluir latidos distantes. Um latido fraco e claro ainda pode receber pontuação elevada.

A decisão deve combinar:

```text
som_de_cao =
    Bark >= BARK_THRESHOLD
    ou Howl >= HOWL_THRESHOLD

som_proximo =
    intensidade_do_evento >= LOUDNESS_THRESHOLD
    e contraste_com_o_fundo >= SNR_THRESHOLD

candidato_a_alerta = som_de_cao e som_proximo
```

Os valores de volume e contraste devem ser definidos por calibração, não por estimativas genéricas.

## 6. Etapas de implementação

### Etapa 1 — Validar câmera e fluxo de áudio

- Confirmar endereço IP, porta, usuário, senha e caminho RTSP.
- Verificar com `ffprobe` se `/stream2` possui trilha de áudio.
- Identificar codec, taxa de amostragem e número de canais.
- Testar `/stream1` se o fluxo secundário não tiver áudio ou se sua qualidade for insuficiente.
- Confirmar se microfone e áudio estão habilitados na TC70.
- Gravar amostras e verificar volume, cortes, eco, ruído e clipping.
- Medir CPU e memória do FFmpeg isoladamente durante aproximadamente dez minutos.

Critério de saída: captura contínua e inteligível, convertida corretamente para 16 kHz mono.

**Execução — 2026-12-07: concluída** (com ressalvas registradas)

- Câmera confirmada: TP-Link Tapo TC70 em `192.168.1.20`. RTSP só ficou acessível (porta 554) após criar a Conta da Câmera no app Tapo. Credenciais armazenadas fora do repositório em `~/.config/latidos/camera.env`.
- Ambos os fluxos (`/stream1` HD e `/stream2` SD) possuem áudio: `pcm_alaw` (G.711 A-law), 8 kHz, mono. Limite de qualidade "telefônica" registrado para a calibração.
- Conversão para 16 kHz mono `s16le` validada com gravações de 60–90 s, sem perda de continuidade.
- FFmpeg isolado por 10 min: CPU média 0,27% (máx. 0,60%), RAM 52,6 MB estáveis (variação de 48 KB). Sem vazamento.
- Sessão de calibração inicial (amostras e rótulos em `samples/`): fundo -37 a -61 dBFS de pico; cães vizinhos distantes -31,7 a -39,2; cão do usuário (latindo de cômodo adjacente) 0,0 (com clipping pontual) a -7,0; barulho de móveis -21,1. Janela de separação entre cão do usuário e vizinhos de ~25–30 dB — promissora, mas ainda baseada em poucos eventos; decisão final só na Etapa 8.
- **Ressalvas adiadas para ajuste fino na calibração (Etapa 8):** clipping em latido forte próximo (sensibilidade do microfone possivelmente alta); verificação de AGC no app Tapo; inteligibilidade subjetiva das amostras.

### Etapa 2 — Preparar ambiente e validar o modelo

- Instalar Docker e o plugin Compose no Debian 13.
- Criar `Dockerfile` e `docker-compose.yml`.
- Instalar NumPy, Requests e `ai-edge-litert` (fixados no `requirements.txt` da imagem).
- Baixar modelo e mapa de classes de fonte confiável.
- Registrar origem, versão e checksum dos arquivos.
- Inspecionar `input_details` e `output_details`.
- Confirmar se o modelo recebe PCM ou espectrograma, formato das entradas e ordem das saídas.
- Confirmar correspondência entre os índices de saída e o mapa de classes.
- Testar com arquivos WAV antes de conectar o detector ao stream.
- Medir tempo de inferência e memória no Core 2.

Critério de saída: inferência correta em arquivos conhecidos e margem confortável para processamento em tempo real.

**Execução — 2026-12-07: concluída** (neste hardware de desenvolvimento; medir no Dell alvo antes de fixar limites)

- Docker 29.10 e Compose v5.8 já instalados; imagem base `python:3.12-slim` + FFmpeg 7.x, dependências fixadas: `ai-edge-litert==2.4.1`, `numpy==2.5.5`, `requests==2.34.2`.
- Modelo `models/yamnet.tflite` (4,1 MB, float32) obtido do bucket oficial `mediapipe-models` (Google); SHA-256 em `models/checksums.sha256`. Mapa de classes do repositório oficial `tensorflow/models` (521 classes), **zero divergências** contra a label list embutida no modelo.
- Assinatura do modelo: entrada `waveform` **[15600]** float32 (PCM de 0,975 s @16 kHz — o modelo recebe PCM, não espectrograma); saída **[1, 521]** float32. Índices: **Bark=70, Howl=72**, Yip=71, Whimper (dog)=75, Dog=69.
- Inferência nos WAVs rotulados da Etapa 1 (janela 0,975 s, hop 0,48 s, sem normalização de pico): cão do usuário (ambos os trechos) Bark 0,67–0,80; humano simulando Bark 0,26–0,33; vizinho grosso distante Bark 0,33; vizinho fino fraco 0,02; fundo e barulho de móveis ≤0,04. Howl ≈0 em todos (sem uivos na amostra — cobrir na Etapa 8).
- Desempenho neste Ryzen 7 5800H: **2,0 ms por inferência** (máx 2,5 ms) contra orçamento de 480 ms por hop — margem de ~240×. RSS 64,6 MB.
- **No servidor alvo (Dell srv2, Pentium Dual-Core E5800 @3,2 GHz, SSSE3 sem SSE4.1/AVX):** a wheel do `ai-edge-litert` morre com SIGILL (exit 132) — binários exigem SSE4.x+. Contingência prevista no plano aplicada: `tflite-runtime==2.14.0` (baseline manylinux2014/SSE2) em `Dockerfile.dell` (python:3.11 + numpy 1.26). **Compatibilidade comprovada no hardware real: 268 ms por inferência (máx 298), RSS 56,7 MB, scores idênticos ao Ryzen.** Margem ~1,8× sobre o orçamento de 480 ms — suficiente, mas sem folga; avaliar `num_threads` e monitorar atraso na Etapa 4.
- Ponto de atenção para calibração: latido distante "grosso" do vizinho pontuou Bark 0,33 — reforça a decisão combinada classe+intensidade do plano.

### Etapa 3 — Implementar captura contínua

O FFmpeg deve selecionar explicitamente a primeira trilha de áudio e gerar PCM em `stdout`, conceitualmente equivalente a:

```bash
ffmpeg -nostdin -rtsp_transport tcp -i "$RTSP_URL" \
  -map 0:a:0 -vn -ac 1 -ar 16000 \
  -c:a pcm_s16le -f s16le pipe:1
```

Requisitos do leitor:

- não presumir que cada leitura retorna o bloco inteiro;
- acumular bytes até completar cada bloco;
- manter buffer circular e filas estritamente limitadas;
- não criar backlog ilimitado de áudio;
- detectar EOF, encerramento do FFmpeg e ausência prolongada de dados;
- registrar erros sem expor a URL com credenciais;
- terminar ou reconectar de maneira controlada quando necessário.

Não aplicar `loudnorm`, `dynaudnorm`, ganho automático ou normalização pelo pico de cada janela.

**Execução — 2026-12-07: concluída**

- `app/audio.py` implementado: comando FFmpeg fixo (`-nostdin -rtsp_transport tcp -use_wallclock_as_timestamps 1 -i URL -map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le -f s16le pipe:1`), leitor com montagem de blocos a partir de leituras parciais, detecção de EOF/morte do processo/ausência prolongada (timeout configurável), coleta de stderr mascarado ao encerrar, e thread produtora com fila estritamente limitada (descarta o bloco mais antigo em saturação) e reconexão com espera progressiva (5s → 60s).
- Sem normalização de ganho, conforme exigido.
- 9 testes unitários/integração passando (blocos parciais, EOF, timeout sem dados, processo morto, fila limitada, máscara de credenciais, comando FFmpeg, validação de config).
- Ao vivo na TC70: 20 s com 99,2% do áudio esperado, 0 descartes, 0 reconexões; queda do FFmpeg forçada (SIGKILL) recuperada com reconexão em 5 s, captura retomando (88,2% no total da janela de 45 s incluindo o gap). Credenciais nunca aparecem nos logs.
- `docker-compose.yml` passou a usar `Dockerfile.dell` (tflite-runtime) como runtime único, já comprovado nos dois hardwares.

### Etapa 4 — Implementar janelamento e inferência

- Preservar o PCM original para medições de amplitude.
- Converter amostras para `float32`, normalmente dividindo os valores `int16` por `32768.0`.
- Usar janelas compatíveis com o modelo; como ponto de partida, janela de 0,96 segundo e avanço de 0,48 segundo.
- Não normalizar cada janela pelo próprio pico, pois isso eliminaria a diferença de intensidade.
- Validar formas, tipos, índices e saídas do modelo.
- Registrar periodicamente tempo de inferência e atraso de processamento.

Se a inferência não acompanhar o áudio, o programa deve sinalizar a condição e evitar atraso crescente.

**Execução — 2026-12-07: concluída**

- `app/model.py`: `YamnetModel` carrega o modelo via `ai_edge_litert` com fallback para `tflite_runtime` (único compatível com o Dell), valida a assinatura (input 1-D float32, 521 saídas), `num_threads` configurável; `StreamWindowor` produz janelas sobrepostas de int16 a partir do fluxo de blocos, preservando o PCM original.
- Conversão int16 → float32 sempre por `/32768.0`; teste garante que o modelo não normaliza a janela pelo pico (janela silenciosa × amplificada produzem scores distintos).
- `main.py` integra captura → janelamento → inferência em modo de observação, com relatório de saúde a cada 5 s (tempo de inferência, backlog) e **controle de atraso crescente**: se o backlog ultrapassar `MAX_BACKLOG_SECONDS` (10 s), a fila é drenada e o processamento recomeça do áudio recente.
- 17 testes passando (alinhamento/sobreposição das janelas com blocos de tamanhos variados, validação de janelas, assinatura do modelo, preservação de entrada e de amplitude).
- Ao vivo na TC70 (G15, 30 s): 61 janelas (≈62,5 esperadas), inferência 6,7 ms de média (2 threads), backlog zero, sem descartes/reconexões, folga de 71,7× sobre o orçamento de 480 ms. **No Dell, a margem será da ordem de 2–3× — monitorar.**

### Etapa 5 — Medir intensidade e ruído de fundo

Calcular, a partir do PCM preservado:

- RMS em dBFS;
- pico em dBFS;
- nível de fundo móvel, calculado em períodos sem evento;
- diferença entre a intensidade do evento e o fundo.

Evitar que o silêncio de uma janela longa dilua um latido curto. Se necessário, calcular RMS em quadros curtos e agregar os quadros ativos ou um percentil alto durante o evento.

Verificar se a câmera utiliza AGC/controle automático de ganho. Se houver opção, testar com AGC desativado, pois ele pode elevar sons distantes e comprimir a diferença entre latidos próximos e distantes.

**Execução — 2026-12-07: concluída** (exceto verificação de AGC no app Tapo — pendência do usuário, herdada da Etapa 1)

- `app/loudness.py`: RMS/pico em dBFS; `EventMeter` divide a janela em quadros de 30 ms e agrega por **energia média dos quadros ativos** (≥ fundo + 10 dB; sem fundo conhecido, usa percentil 80), com fallback de percentil e contagem de amostras clipadas; `BackgroundTracker` = média móvel exponencial (α=0,1) em domínio de energia, atualizada **somente em janelas sem candidato**.
- Modo de observação do `main.py` passa a registrar por candidato: bark, howl, rms_evento, pico, rms_fundo, contraste e clipped (formato compatível com o log de calibração previsto na Etapa 8).
- 27 testes passando, incluindo validação contra os WAVs rotulados da Etapa 1: picos batem (±1,5 dB) e âncoras reais de contraste — cão do usuário 38,6–53,2 dB acima do fundo, vizinhos 16,1–20,3 dB (separação mínima observada ~18 dB; âncoras fixadas com folga).
- Ao vivo (30 s, ambiente silencioso): pipeline estável, inferência 6,4 ms, backlog zero.

### Etapa 6 — Implementar confirmação temporal

Classes iniciais:

- `Bark`;
- `Howl`.

`Yip` e `Whimper (dog)` poderão ser avaliadas posteriormente. A classe genérica `Dog` não deve disparar alertas sozinha.

Configuração inicial de teste:

- três candidatos positivos entre as últimas cinco análises;
- sequência configurável de resultados negativos para encerrar o evento;
- um alerta por evento;
- intervalo mínimo inicial de 60 segundos entre alertas;
- limiares independentes para classificação, intensidade e contraste.

Esses valores são pontos de partida e devem ser ajustados por calibração.

**Execução — 2026-12-07: concluída** (valores iniciais ajustados com base nos dados reais)

- `app/events.py`: `decide()` implementa exatamente a regra combinada do plano (classe E intensidade E contraste; contraste desconhecido = não candidato); `EventStateMachine` abre evento após N candidatos nas últimas M análises (janela deslizante), encerra após `EVENT_END_MISSES` janelas sem candidato, dispara **um alerta por evento** com cooldown global; eventos suprimidos por cooldown são contabilizados separadamente.
- Limiares iniciais derivados das medições reais de 2026-12-07: BARK=0,5 (cão 0,67–0,85; demais ≤0,41), HOWL=0,5 (sem dados — calibrar na Etapa 8), LOUDNESS=-40 dBFS (cão -27,5/-12,9; vizinho -45,8), SNR=25 dB (cão 38,6–53,2; vizinho 20,3).
- **Ajuste em relação ao ponto de partida do plano (3 em 5 → 2 em 3):** a validação ponta a ponta com o WAV rotulado mostrou que um surto isolado de ~1 s gera apenas 2–3 janelas candidatas (janela 0,975 s, hop 0,48 s), e que scores do mesmo latido variam 0,33–0,85 conforme o alinhamento da janela. Documentado como valor inicial; a Etapa 8 reavalia com latidos reais em sequência.
- **Correção de robustez no fundo móvel** (defeito encontrado na validação E2E): o EMA em energia absorvia o próprio evento (uma janela de latido a ~40 dB acima do fundo inflava o fundo na hora, destruindo o contraste das janelas seguinte do mesmo evento). Soluções: `BackgroundTracker` ignora updates com RMS acima de fundo + 15 dB (spike guard), e o fundo congela durante evento ativo — ambos consistentes com "fundo calculado em períodos sem evento" (plano §5).
- Testes: 41 passando, incluindo unidade (decisão combinada, janela deslizante, encerramento, cooldown) e **E2E com o WAV rotulado pelo caminho de produção** — o cão do usuário gera exatamente 1 alerta; humano simulando, móveis e vizinhos não geram evento; cooldown contabilizado corretamente.

### Etapa 7 — Implementar notificações assíncronas

- Separar o notificador do loop de captura.
- Usar fila pequena e limitada.
- Definir timeout em todas as requisições.
- Aplicar tentativas limitadas com espera progressiva.
- Agrupar ou descartar alertas duplicados já pendentes.
- Manter a detecção funcionando quando a internet estiver indisponível.
- Enviar inicialmente apenas data, tipo de evento e pontuações/medições necessárias; não enviar áudio por padrão.
- Para ntfy, utilizar tópico longo e difícil de adivinhar.

**Execução — 2026-12-07: concluída** (teste com serviço externo real pendente de tópico do usuário)

- `app/notifiers.py`: `NotificationService` em thread própria — fila limitada (padrão 5, não-bloqueante para o detector: em saturação descarta a mais antiga), timeout em toda requisição, retry com espera progressiva (base×tentativa, `NOTIFY_MAX_ATTEMPTS=3`) e parada limpa; alertas do mesmo tipo já pendentes são **agrupados** em uma única notificação.
- Canais: `NtfyNotifier` (POST com Title/Priority; tópico mascarado nos logs) e `WebhookNotifier` (JSON); `NOTIFIER=none` desativa. Telegram pode ser adicionado implementando o protocolo `Notifier`.
- Mensagem contém só data, tipo e métricas (bark, howl, rms, pico, contraste, clipped) — nenhum áudio.
- 56 testes passando, incluindo integração HTTP real contra servidor local: POST do ntfy (path/título/corpo), webhook JSON, destino offline retornando False sem exceção, retry até sucesso, desistência após máximo de tentativas, deduplicação e fila limitada.
- Detecção independe de internet: o detector só faz `enqueue` não-bloqueante; falhas de rede consomem tentativas e descartam sem afetar a captura.

**Ajuste — 2026-12-09: identificação de latidos e uivos**

- `classificar()` identifica quais classes atingiram seus limiares; a máquina de estados conserva essa origem durante a confirmação e produz eventos `latido`, `uivo` ou `latido_e_uivo`, mantendo um único alerta por evento e cooldown global.
- Logs e notificações usam o tipo confirmado, em vez de rotular todo evento como latido. Eventos mistos usam o título "Latido e uivo detectados" e agrupamento próprio na fila.
- Os limiares e as regras de intensidade, contraste e confirmação temporal não foram alterados. `HOWL_THRESHOLD=0,5` permanece provisório até validação com uivos reais rotulados.

**Ajuste — 2026-12-10: ntfy auto-hospedado com autenticação**

- Serviço `ntfy` (`v2.38.4`) adicionado ao Compose, publicado apenas em `192.168.1.5:2586` e exposto pelo Cloudflare Tunnel existente em `https://ntfy.nosotros.ong.br`; localmente o SWAG faz proxy para `192.168.1.5:2586`. Passo a passo em `docs/alarme-ntfy.md`.
- `NtfyNotifier` passa a enviar `Authorization: Bearer <NTFY_TOKEN>` e tags por evento (`dog`, `wolf`, `dog,wolf`). Acesso anônimo negado (`deny-all`); `detector-audio` tem ACL `write-only` e cada celular tem usuário `read-only`.
- `NTFY_URL` usa `http://ntfy.:80` (ponto final) para impedir que o `search nosotros.ong.br` + `ndots:2` herdado do host resolva `ntfy` pelo DNS público da Cloudflare.
- 72 testes passando; validação de ponta a ponta no Android (F-Droid, WebSockets e bateria sem restrições) com `NOTIFIER=ntfy` ativo em produção.

### Etapa 8 — Calibrar com gravações reais

Criar conjuntos rotulados:

- cães do usuário latindo alto;
- cães do usuário em diferentes posições e distâncias;
- cães do vizinho latindo mais baixo e distante;
- vozes, televisão, música, portas, veículos e outros ruídos;
- silêncio e ruído ambiente sem cães.

Separar dados de calibração e validação.

Durante o modo de observação, registrar:

```text
timestamp
score_bark
score_howl
rms_evento_dbfs
pico_evento_dbfs
rms_fundo_dbfs
contraste_evento_fundo_db
decisao_dos_limiares
rotulo_manual_da_amostra
```

Avaliar se as distribuições dos cães do usuário e do vizinho apresentam separação útil. Se houver grande sobreposição, não prometer distinção confiável apenas por amplitude. Nesse caso, avaliar outro posicionamento de câmera/microfone ou um classificador específico treinado com gravações dos dois contextos.

### Etapa 9 — Instalar com Docker Compose

Criar `Dockerfile` (imagem slim com FFmpeg e dependências Python fixadas) e `docker-compose.yml` com:

- `restart: unless-stopped` para reinício após falhas e na inicialização do Docker;
- `env_file` para segredos e configuração, com permissões restritas e fora do versionamento;
- volume para o modelo e mapa de classes (`models/`), de modo que nada seja baixado a cada subida;
- healthcheck simples (ex.: verificação de processo ou arquivo de saúde atualizado pelo programa);
- driver de logging com rotação (journald ou json-file com `max-size`/`max-file`);
- `cpus` e `mem_limit` definidos somente após medir o consumo real;
- rede sem portas publicadas, pois o container só precisa de saída para a câmera e para o serviço de notificação.

Dividir a recuperação:

- falhas transitórias do stream: tentativas controladas pelo programa;
- encerramento inesperado ou falha irrecuperável: reinício pelo Docker (`restart: unless-stopped`).

Opcionalmente, uma unidade systemd mínima pode garantir que o Docker suba o compose na inicialização do servidor, mas a recuperação do processo fica a cargo da política de restart.

**Execução — 2026-12-07: concluída** (deploy real no srv2/Dell)

- `main.py` em modo serviço: `CAPTURE_SECONDS=0` roda continuamente até SIGTERM/SIGINT (parada graciosa com drenagem do notificador); health file atualizado a cada 15 s (`HEALTH_FILE`, default `/tmp/detector.health`).
- `Dockerfile.dell` com HEALTHCHECK (freshness do health file, start-period 45 s); compose com `init: true`, `stop_grace_period: 30s`, logging com rotação, sem portas publicadas.
- Limites iniciais a partir das medições do E5800: `cpus: "1.5"`, `mem_limit: 384m` — **revalidar após o teste de 72 h**.
- Deploy no srv2: `.env` criado (permissão 600, fora do versionamento) com `NOTIFIER=none` (modo de observação pura para a Etapa 8); `docker compose up -d`; container **healthy** processando a TC70 ao vivo: inferência ~197–280 ms (≈200 ms estável), backlog ≤0,3 s, zero descartes/reconexões, ~125 janelas/57 s (ritmo esperado ~2,1/s). Consumo medido: **CPU ~131% (1,3 dos 2 núcleos), RAM 140,5 MiB**.
- Unidade `systemd/latidos-compose.service` disponibilizada (opcional; com `restart: unless-stopped` o Docker já recria o container no boot).

### Etapa 10 — Painel diário de episódios

**Execução — 2026-12-09: concluída**

- `app/dashboard.py` gera HTML interativo autônomo, sem dependências externas, com duas faixas de calor e linha do tempo no mesmo eixo de 00:00 a 24:00. A data pode ser informada por `--data`; por padrão, usa ontem no fuso local da máquina.
- O parser filtra pelo segundo timestamp (horário local), reconstrói episódios encerrados e inclui tanto alertas emitidos quanto suprimidos por cooldown. Os 144 blocos de 10 minutos distinguem zero episódios de ausência de monitoramento.
- A faixa de uivos usa o maior `howl_max` dos registros de saúde por bloco e é identificada como probabilidade máxima, não como confirmação independente de uivo. Na linha do tempo, preenchimento e anel representam separadamente `bark_max` e `howl_max`.
- O parser aceita o formato antigo e o formato com `tipo` e `howl_max` no encerramento, preservando eventos `latido`, `uivo` e `latido_e_uivo`. O início e a duração são aproximados pela associação temporal entre observações, confirmação e encerramento, pois o formato antigo não tem identificador de episódio.
- Validação do dia local 08/12/2026: 307 episódios encerrados, 51 alertas emitidos, 256 suprimidos, 1.221 observações e 16.865 registros de saúde, reproduzindo os totais de referência. Maior atividade em 16:00–16:10 (39 episódios), maior `bark_max` 0,94 e maior probabilidade de uivo 0,92.
- Todos os 307 episódios tiveram confirmação e observações associadas; 1.173 observações entraram nesses episódios e 48 ficaram fora da reconstrução, compatíveis com candidatos não confirmados ou limites da associação temporal.
- A renderização foi exercitada no Chromium: 288 células, 307 pontos, tooltips, zoom/reset e ausência de erros JavaScript ou endereços RTSP na saída. Logs e painéis HTML/PNG gerados permanecem fora do versionamento.

## 7. Configuração prevista

Usar variáveis equivalentes a:

```text
RTSP_URL=
RTSP_TRANSPORT=tcp
AUDIO_SAMPLE_RATE=16000
WINDOW_SECONDS=0.96
HOP_SECONDS=0.48
BARK_THRESHOLD=
HOWL_THRESHOLD=
LOUDNESS_THRESHOLD=
SNR_THRESHOLD=
DETECTIONS_REQUIRED=3
DETECTION_WINDOW=5
EVENT_END_MISSES=
ALERT_COOLDOWN_SECONDS=60
NOTIFIER=ntfy
NTFY_URL=http://ntfy.:80
NTFY_TOPIC=alertas-caes
NTFY_TOKEN=
LOG_LEVEL=INFO
```

Não preencher limiares de classificação ou intensidade como valores definitivos antes da calibração.

O arquivo real de segredos deve ter permissões restritas e não deve ser versionado. Disponibilizar somente um arquivo de exemplo sem credenciais.

## 8. Estrutura sugerida do código

Separar responsabilidades, sem exigir exatamente estes nomes:

```text
app/main.py             # inicialização e coordenação
app/audio.py            # subprocesso FFmpeg e leitura PCM
app/model.py            # adaptação da entrada e inferência YAMNet
app/loudness.py         # RMS, pico, fundo e contraste
app/events.py           # confirmação temporal e cooldown
app/notifiers.py        # ntfy e alternativas
app/config.py           # configuração e validação
app/dashboard.py        # parser dos logs e painel diário interativo
Dockerfile
docker-compose.yml
.dockerignore
models/                 # modelo e mapa de classes (montado como volume)
tests/                  # testes unitários e integração com WAVs
systemd/                # unidade opcional para subir o compose na inicialização
requirements.txt
README.md
```

## 9. Testes obrigatórios

1. Conversão PCM e preservação de amplitude.
2. Janelas, sobreposição e leitura parcial de blocos.
3. Correspondência entre saídas do modelo e classes.
4. Medição de RMS, pico, fundo e contraste.
5. Confirmação temporal, encerramento do evento e cooldown.
6. Separação das amostras reais de cães próximos e distantes.
7. Uma única notificação por evento.
8. Internet indisponível sem bloqueio da captura.
9. Reinício da câmera com recuperação automática.
10. Queda de rede sem loop acelerado de tentativas.
11. Encerramento do FFmpeg com recuperação controlada.
12. Operação por pelo menos 72 horas sem crescimento contínuo de memória.

## 10. Critérios de aceitação

- O serviço processa somente áudio em operação normal.
- O modelo acompanha o fluxo em tempo real com margem.
- Não há filas ilimitadas nem atraso crescente.
- Os resultados dos testes com WAVs são reproduzíveis.
- O modo de observação permite medir falsos alertas por hora e detecções corretas.
- O envio de notificações não interfere na captura.
- Quedas de câmera, rede e FFmpeg são recuperadas sem intervenção manual.
- O consumo de CPU e memória foi medido e considerado aceitável para o equipamento.
- A separação por intensidade só é habilitada como critério de alerta depois de demonstrar separação útil nas gravações reais.

## 11. Ordem de execução recomendada

1. Validar RTSP e áudio.
2. Validar o modelo TFLite e suas entradas/saídas.
3. Medir FFmpeg e inferência no hardware.
4. Implementar detecção offline com WAVs.
5. Implementar captura contínua.
6. Acrescentar intensidade, ruído de fundo e contraste.
7. Operar em modo de observação e calibrar.
8. Habilitar alertas assíncronos.
9. Implantar com Docker Compose (Dockerfile, compose, env_file protegido) e proteger o serviço.
10. Executar testes de falha e operação prolongada.

## 12. Limitação esperada

A solução proposta diferencia principalmente sons fortes/próximos de fracos/distantes. Ela não identifica individualmente os cães. Latidos e uivos ocasionais fora do padrão, alterações de posição, AGC e condições acústicas podem gerar falsos positivos ou falsos negativos. A decisão sobre a confiabilidade deve ser baseada nas gravações e métricas obtidas na instalação real.
