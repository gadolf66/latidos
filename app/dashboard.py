"""Painel diário interativo gerado a partir dos logs locais do detector."""
from __future__ import annotations

import argparse
import html
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

BLOCK_MINUTES = 10
BLOCKS_PER_DAY = 24 * 60 // BLOCK_MINUTES
OBSERVATION_GAP_S = 2.0

_LOCAL_LINE = re.compile(
    r"^(?:\S+Z\s+)?"
    r"(?P<local>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(?P<ms>\d{3})\s+"
    r"(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+\S+\s+(?P<message>.*)$"
)
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+|nan)"


def _number(message: str, name: str) -> float | None:
    match = re.search(rf"(?:^|\s){re.escape(name)}=({_NUMBER})", message)
    if not match:
        return None
    value = float(match.group(1))
    return value if math.isfinite(value) else None


def _integer(message: str, name: str, default: int = 0) -> int:
    match = re.search(rf"(?:^|\s){re.escape(name)}=(-?\d+)", message)
    return int(match.group(1)) if match else default


def _local_timestamp(line: str) -> tuple[datetime, str] | None:
    match = _LOCAL_LINE.match(line.strip())
    if not match:
        return None
    timestamp = datetime.strptime(match.group("local"), "%Y-%m-%d %H:%M:%S")
    timestamp = timestamp.replace(microsecond=int(match.group("ms")) * 1000)
    return timestamp, match.group("message")


def _kind(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip().replace(" ", "_")


@dataclass(frozen=True)
class Observation:
    timestamp: datetime
    bark: float
    howl: float


@dataclass
class _OpenEpisode:
    confirmed_at: datetime
    alert_emitted: bool
    kind: str | None
    alert_bark: float | None
    alert_howl: float | None
    observations: list[Observation] = field(default_factory=list)


@dataclass(frozen=True)
class Episode:
    start: datetime | None
    end: datetime
    position: datetime
    bark_max: float
    howl_max: float | None
    rms_max: float | None
    contraste_max: float | None
    clipped: int
    janelas: int
    alert_emitted: bool | None
    kind: str | None
    observation_count: int
    association: str
    howl_source: str


@dataclass(frozen=True)
class Block:
    index: int
    episode_count: int
    howl_max: float | None
    monitored: bool
    health_records: int


@dataclass(frozen=True)
class Dashboard:
    day: date
    episodes: tuple[Episode, ...]
    blocks: tuple[Block, ...]
    observation_count: int
    health_record_count: int

    @property
    def alerts_emitted(self) -> int:
        return sum(episode.alert_emitted is True for episode in self.episodes)

    @property
    def alerts_suppressed(self) -> int:
        return sum(episode.alert_emitted is False for episode in self.episodes)

    @property
    def episodes_without_observations(self) -> int:
        return sum(episode.observation_count == 0 for episode in self.episodes)

    @property
    def closures_without_confirmation(self) -> int:
        return sum(
            episode.association == "encerramento_sem_confirmacao"
            for episode in self.episodes
        )

    @property
    def unassociated_observations(self) -> int:
        associated = sum(episode.observation_count for episode in self.episodes)
        return max(0, self.observation_count - associated)


def _close_episode(
    closed_at: datetime,
    message: str,
    opened: _OpenEpisode | None,
) -> Episode:
    observations = opened.observations if opened else []
    closure_howl = _number(message, "howl_max")
    observation_howl = max((item.howl for item in observations), default=None)
    if observation_howl is None:
        howl_max = closure_howl
        howl_source = "encerramento" if closure_howl is not None else "indisponivel"
    elif closure_howl is None:
        howl_max = observation_howl
        howl_source = "observacoes"
    else:
        howl_max = max(observation_howl, closure_howl)
        howl_source = "observacoes_e_encerramento"

    start = observations[0].timestamp if observations else None
    position = start if start is not None and start.date() == closed_at.date() else closed_at
    bark_max = _number(message, "bark_max")
    if bark_max is None:
        bark_max = opened.alert_bark if opened and opened.alert_bark is not None else 0.0
    if opened:
        association = (
            "confirmacao_e_observacoes" if observations
            else "confirmacao_sem_observacoes"
        )
        alert_emitted = opened.alert_emitted
        kind = _kind(_message_field(message, "tipo")) or opened.kind
    else:
        association = "encerramento_sem_confirmacao"
        alert_emitted = None
        kind = _kind(_message_field(message, "tipo"))

    return Episode(
        start=start,
        end=closed_at,
        position=position,
        bark_max=bark_max,
        howl_max=howl_max,
        rms_max=_number(message, "rms_max"),
        contraste_max=_number(message, "contraste_max"),
        clipped=_integer(message, "clipped"),
        janelas=_integer(message, "janelas"),
        alert_emitted=alert_emitted,
        kind=kind,
        observation_count=len(observations),
        association=association,
        howl_source=howl_source,
    )


def _message_field(message: str, name: str) -> str | None:
    match = re.search(rf"(?:^|\s){re.escape(name)}=([^\s]+)", message)
    return match.group(1) if match else None


def parse_log(lines: Iterable[str], target_day: date) -> Dashboard:
    """Reconstrói episódios encerrados e agrega saúde pelo timestamp local."""
    episodes: list[Episode] = []
    opened: _OpenEpisode | None = None
    pending: list[Observation] = []
    observation_count = 0
    health_counts = [0] * BLOCKS_PER_DAY
    health_howl: list[float | None] = [None] * BLOCKS_PER_DAY

    for line in lines:
        parsed = _local_timestamp(line)
        if parsed is None:
            continue
        timestamp, message = parsed

        if message.startswith("observação:"):
            observation = Observation(
                timestamp=timestamp,
                bark=_number(message, "bark") or 0.0,
                howl=_number(message, "howl") or 0.0,
            )
            if timestamp.date() == target_day:
                observation_count += 1
            if opened is not None:
                opened.observations.append(observation)
            else:
                if pending:
                    gap = (timestamp - pending[-1].timestamp).total_seconds()
                    if gap < 0 or gap > OBSERVATION_GAP_S:
                        pending = []
                pending.append(observation)
            continue

        if message.startswith("ALERTA:") and " confirmado (" in message:
            match = re.match(r"ALERTA:\s*(.+?)\s+confirmado\s*\(", message)
            opened = _OpenEpisode(
                confirmed_at=timestamp,
                alert_emitted=True,
                kind=_kind(match.group(1)) if match else "latido",
                alert_bark=_number(message, "bark"),
                alert_howl=_number(message, "howl"),
                observations=pending,
            )
            pending = []
            continue

        if message.startswith("evento confirmado") and "alerta suprimido" in message:
            match = re.match(r"evento confirmado\s*\(([^)]+)\)", message)
            opened = _OpenEpisode(
                confirmed_at=timestamp,
                alert_emitted=False,
                kind=_kind(match.group(1)) if match else "latido",
                alert_bark=None,
                alert_howl=None,
                observations=pending,
            )
            pending = []
            continue

        if message.startswith("evento encerrado:"):
            episode = _close_episode(timestamp, message, opened)
            if episode.end.date() == target_day:
                episodes.append(episode)
            opened = None
            pending = []
            continue

        if message.startswith("saúde:") and timestamp.date() == target_day:
            index = _block_index(timestamp)
            health_counts[index] += 1
            howl_max = _number(message, "howl_max")
            if howl_max is not None:
                current = health_howl[index]
                health_howl[index] = howl_max if current is None else max(current, howl_max)

    block_counts = [0] * BLOCKS_PER_DAY
    for episode in episodes:
        block_counts[_block_index(episode.position)] += 1
    blocks = tuple(
        Block(
            index=index,
            episode_count=block_counts[index],
            howl_max=health_howl[index],
            monitored=health_counts[index] > 0,
            health_records=health_counts[index],
        )
        for index in range(BLOCKS_PER_DAY)
    )
    return Dashboard(
        day=target_day,
        episodes=tuple(sorted(episodes, key=lambda item: item.position)),
        blocks=blocks,
        observation_count=observation_count,
        health_record_count=sum(health_counts),
    )


def load_dashboard(path: str | Path, target_day: date) -> Dashboard:
    with Path(path).open(encoding="utf-8", errors="replace") as lines:
        return parse_log(lines, target_day)


def _block_index(timestamp: datetime) -> int:
    seconds = timestamp.hour * 3600 + timestamp.minute * 60 + timestamp.second
    return min(seconds // (BLOCK_MINUTES * 60), BLOCKS_PER_DAY - 1)


def _minutes(timestamp: datetime) -> float:
    return (
        timestamp.hour * 60 + timestamp.minute
        + timestamp.second / 60 + timestamp.microsecond / 60_000_000
    )


def _clock(minutes: float) -> str:
    total_seconds = round(minutes * 60)
    hours, remainder = divmod(total_seconds, 3600)
    mins, seconds = divmod(remainder, 60)
    if seconds:
        return f"{hours:02d}:{mins:02d}:{seconds:02d}"
    return f"{hours:02d}:{mins:02d}"


def _json_value(value: float | None) -> float | None:
    return round(value, 6) if value is not None else None


def _dashboard_payload(dashboard: Dashboard) -> dict[str, object]:
    peak = max(dashboard.blocks, key=lambda block: block.episode_count)
    kinds: dict[str, int] = {}
    for episode in dashboard.episodes:
        kind = episode.kind or "nao_informado"
        kinds[kind] = kinds.get(kind, 0) + 1
    return {
        "date": dashboard.day.isoformat(),
        "counts": {
            "episodes": len(dashboard.episodes),
            "alerts": dashboard.alerts_emitted,
            "suppressed": dashboard.alerts_suppressed,
            "observations": dashboard.observation_count,
            "health": dashboard.health_record_count,
            "without_observations": dashboard.episodes_without_observations,
            "without_confirmation": dashboard.closures_without_confirmation,
            "unassociated_observations": dashboard.unassociated_observations,
        },
        "kinds": kinds,
        "summary": {
            "peak_start": _clock(peak.index * BLOCK_MINUTES),
            "peak_end": _clock((peak.index + 1) * BLOCK_MINUTES),
            "peak_count": peak.episode_count,
            "bark_max": _json_value(max(
                (episode.bark_max for episode in dashboard.episodes), default=None
            )),
            "howl_max": _json_value(max(
                (block.howl_max for block in dashboard.blocks if block.howl_max is not None),
                default=None,
            )),
            "monitored_blocks": sum(block.monitored for block in dashboard.blocks),
        },
        "blocks": [
            {
                "index": block.index,
                "start": block.index * BLOCK_MINUTES,
                "end": (block.index + 1) * BLOCK_MINUTES,
                "episodes": block.episode_count,
                "howl": _json_value(block.howl_max),
                "monitored": block.monitored,
                "health": block.health_records,
            }
            for block in dashboard.blocks
        ],
        "episodes": [
            {
                "id": index + 1,
                "start": episode.start.isoformat() if episode.start else None,
                "end": episode.end.isoformat(),
                "minute": round(_minutes(episode.position), 6),
                "bark": _json_value(episode.bark_max),
                "howl": _json_value(episode.howl_max),
                "rms": _json_value(episode.rms_max),
                "contrast": _json_value(episode.contraste_max),
                "clipped": episode.clipped,
                "windows": episode.janelas,
                "alert": episode.alert_emitted,
                "kind": episode.kind,
                "observations": episode.observation_count,
                "association": episode.association,
                "howl_source": episode.howl_source,
            }
            for index, episode in enumerate(dashboard.episodes)
        ],
    }


def render_html(dashboard: Dashboard, source_name: str) -> str:
    payload = _dashboard_payload(dashboard)
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    data = data.replace("</", "<\\/")
    summary = payload["summary"]
    peak = (
        f"{summary['peak_start']}–{summary['peak_end']} "
        f"({summary['peak_count']} episódios)"
        if summary["peak_count"] else "Sem episódios confirmados"
    )
    bark_max = summary["bark_max"]
    howl_max = summary["howl_max"]
    replacements = {
        "__DATE__": html.escape(dashboard.day.strftime("%d/%m/%Y")),
        "__SOURCE__": html.escape(Path(source_name).name),
        "__EPISODES__": str(len(dashboard.episodes)),
        "__ALERTS__": str(dashboard.alerts_emitted),
        "__SUPPRESSED__": str(dashboard.alerts_suppressed),
        "__PEAK__": html.escape(peak),
        "__BARK_MAX__": f"{bark_max:.2f}" if bark_max is not None else "—",
        "__HOWL_MAX__": f"{howl_max:.2f}" if howl_max is not None else "—",
        "__OBSERVATIONS__": str(dashboard.observation_count),
        "__UNASSOCIATED__": str(dashboard.unassociated_observations),
        "__HEALTH__": str(dashboard.health_record_count),
        "__COVERAGE__": str(summary["monitored_blocks"]),
        "__DATA__": data,
    }
    page = _HTML_TEMPLATE
    for marker, value in replacements.items():
        page = page.replace(marker, value)
    return page


_HTML_TEMPLATE = r"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Painel de episódios — __DATE__</title>
<style>
:root{color-scheme:light;--ink:#172033;--muted:#64748b;--line:#dbe3ec;--paper:#f4f7fb;--card:#fff;--orange:#c2410c;--purple:#6d28d9}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font-family:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;line-height:1.45}
main{max-width:1540px;margin:auto;padding:32px 28px 24px}.eyebrow{color:var(--orange);font-size:12px;font-weight:750;letter-spacing:.12em;text-transform:uppercase}h1{font-size:clamp(25px,3vw,39px);line-height:1.12;margin:7px 0 8px;letter-spacing:-.035em}.subtitle{color:var(--muted);margin:0 0 24px}.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:18px}.card{background:var(--card);border:1px solid #e5ebf2;border-radius:14px;padding:16px 18px;box-shadow:0 2px 10px #17203305}.label{font-size:12px;color:var(--muted);font-weight:650}.value{font-size:25px;font-weight:760;margin-top:4px;letter-spacing:-.025em}.detail{font-size:12px;color:var(--muted);margin-top:3px}.panel{background:var(--card);border:1px solid #e5ebf2;border-radius:16px;padding:18px 18px 12px;box-shadow:0 4px 20px #17203308}.toolbar{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}.toolbar h2{font-size:16px;margin:0}.controls{display:flex;align-items:center;gap:7px}.hint{font-size:12px;color:var(--muted);margin-right:5px}button{border:1px solid #ccd6e2;background:#fff;color:var(--ink);border-radius:8px;padding:6px 11px;font:inherit;font-size:12px;cursor:pointer}button:hover{background:#f1f5f9}button:focus-visible{outline:3px solid #a78bfa;outline-offset:2px}#chart{width:100%;overflow:hidden;touch-action:none}svg{display:block;width:100%;height:auto;min-height:440px;user-select:none}.axis text{font-size:12px;fill:#64748b}.row-label{font-size:13px;font-weight:700;fill:#263248}.legend-label{font-size:11px;fill:#64748b}.cell,.episode{cursor:crosshair}.cell:focus,.episode:focus{outline:none;stroke:#111827;stroke-width:3}.note{font-size:12px;color:var(--muted);margin:12px 2px 0;max-width:1200px}.note strong{color:#475569}.meta{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;border-top:1px solid #e8edf3;margin-top:14px;padding-top:12px;font-size:11px;color:#718096}#tooltip{position:fixed;z-index:5;pointer-events:none;display:none;max-width:330px;background:#111827f2;color:#f8fafc;border-radius:10px;padding:11px 13px;box-shadow:0 8px 30px #0003;font-size:12px;line-height:1.55}#tooltip strong{color:#fff}#tooltip .muted{color:#cbd5e1}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
@media(max-width:900px){main{padding:22px 12px}.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.panel{padding:14px 6px}.toolbar{padding:0 8px}.hint{display:none}}
@media print{body{background:#fff}main{max-width:none;padding:0}.controls{display:none}.panel,.card{box-shadow:none;break-inside:avoid}}
</style>
</head>
<body>
<main>
<header>
<div class="eyebrow">Monitoramento acústico · dia local</div>
<h1>Episódios de latido e probabilidade de uivo</h1>
<p class="subtitle">__DATE__ · 144 blocos de 10 minutos · os dois gráficos compartilham o eixo de 00:00 a 24:00</p>
</header>
<section class="cards" aria-label="Resumo do dia">
<div class="card"><div class="label">Episódios confirmados encerrados</div><div class="value">__EPISODES__</div><div class="detail">Não representa latidos individuais</div></div>
<div class="card"><div class="label">Alertas emitidos / suprimidos</div><div class="value">__ALERTS__ <span style="color:#94a3b8">/</span> __SUPPRESSED__</div><div class="detail">Eventos suprimidos permanecem nos gráficos</div></div>
<div class="card"><div class="label">Bloco de maior atividade</div><div class="value" style="font-size:20px">__PEAK__</div><div class="detail">Maior bark_max do dia: __BARK_MAX__</div></div>
<div class="card"><div class="label">Maior probabilidade de uivo</div><div class="value">__HOWL_MAX__</div><div class="detail">Probabilidade, não uivo confirmado</div></div>
</section>
<section class="panel" aria-label="Mapa de calor e linha do tempo sincronizados">
<div class="toolbar"><h2>Atividade ao longo do dia</h2><div class="controls"><span class="hint">Arraste para deslocar · roda do mouse para zoom</span><button id="zoom-out" type="button" aria-label="Afastar zoom">−</button><button id="zoom-in" type="button" aria-label="Aproximar zoom">+</button><button id="reset" type="button">Dia inteiro</button></div></div>
<div id="chart" role="img" aria-label="Mapa de calor de episódios e probabilidade máxima de uivo, seguido da linha do tempo de episódios confirmados"></div>
<p class="note"><strong>Como ler:</strong> no mapa, a faixa superior conta episódios confirmados, incluindo alertas suprimidos; a inferior usa o maior <code>howl_max</code> dos registros de saúde em cada bloco. Na linha do tempo, o preenchimento representa <code>bark_max</code> e o anel representa <code>howl_max</code>, sem combinar as escalas. Anel cinza indica valor indisponível.</p>
<p class="note"><strong>Associação aproximada:</strong> o início é a primeira observação do grupo temporal ligado à confirmação; o fim é o encerramento do evento. Sem observações associadas, o ponto fica no horário de encerramento. A duração é aproximada: candidatos não confirmados e eventos sem identificador explícito limitam a reconstrução. Registros recentes preservam o tipo do evento e também aproveitam o <code>howl_max</code> do encerramento.</p>
<div class="meta"><span>Fonte: __SOURCE__ · __OBSERVATIONS__ observações (__UNASSOCIATED__ fora dos episódios reconstruídos) · __HEALTH__ registros de saúde</span><span>Cobertura: __COVERAGE__/144 blocos monitorados · duração aproximada</span></div>
</section>
</main>
<div id="tooltip" role="tooltip"></div>
<script id="dashboard-data" type="application/json">__DATA__</script>
<script>
(function(){
"use strict";
const data=JSON.parse(document.getElementById("dashboard-data").textContent);
const NS="http://www.w3.org/2000/svg";
const chart=document.getElementById("chart"),tip=document.getElementById("tooltip");
const W=1440,left=190,right=38,plotW=W-left-right,heatTop=42,rowH=35,rowGap=15,timelineTop=248;
let view={start:0,end:1440},drag=null,visibleEpisodes=[];
const svg=el("svg",{viewBox:"0 0 "+W+" 650",role:"presentation"});chart.appendChild(svg);
const defs=el("defs"),grid=el("g"),heat=el("g"),legend=el("g"),points=el("g"),axis=el("g",{"class":"axis"});
svg.append(defs,grid,heat,legend,points,axis);
const pattern=el("pattern",{id:"no-data",width:7,height:7,patternUnits:"userSpaceOnUse",patternTransform:"rotate(45)"});
pattern.append(el("rect",{width:7,height:7,fill:"#e2e8f0"}),el("line",{x1:0,y1:0,x2:0,y2:7,stroke:"#94a3b8","stroke-width":2}));defs.appendChild(pattern);
function gradient(id,stops){const g=el("linearGradient",{id:id});stops.forEach(function(s){g.appendChild(el("stop",{offset:s[0],"stop-color":s[1]}));});defs.appendChild(g);}
const orange=["#fff7ed","#fed7aa","#fb923c","#ea580c","#9a3412"],purple=["#faf5ff","#e9d5ff","#c084fc","#8b5cf6","#5b21b6"];
gradient("episode-gradient",[["0%",orange[0]],["100%",orange[4]]]);gradient("howl-gradient",[["0%",purple[0]],["100%",purple[4]]]);
function el(name,attrs){const node=document.createElementNS(NS,name);if(attrs)Object.keys(attrs).forEach(function(k){node.setAttribute(k,attrs[k]);});return node;}
function clear(node){while(node.firstChild)node.removeChild(node.firstChild);}
function text(parent,x,y,value,attrs){const n=el("text",Object.assign({x:x,y:y},attrs||{}));n.textContent=value;parent.appendChild(n);return n;}
function clamp(v,a,b){return Math.max(a,Math.min(b,v));}
function mix(a,b,t){const pa=[1,3,5].map(function(i){return parseInt(a.slice(i,i+2),16);}),pb=[1,3,5].map(function(i){return parseInt(b.slice(i,i+2),16);});return "#"+pa.map(function(v,i){return Math.round(v+(pb[i]-v)*t).toString(16).padStart(2,"0");}).join("");}
function color(stops,t){t=clamp(t,0,1);const p=t*(stops.length-1),i=Math.min(Math.floor(p),stops.length-2);return mix(stops[i],stops[i+1],p-i);}
function x(minute){return left+(minute-view.start)/(view.end-view.start)*plotW;}
function fmt(minute,withSeconds){minute=clamp(minute,0,1440);let total=Math.round(minute*60),h=Math.floor(total/3600),m=Math.floor(total%3600/60),s=total%60;return String(h).padStart(2,"0")+":"+String(m).padStart(2,"0")+(withSeconds&&s?":"+String(s).padStart(2,"0"):"");}
function fmtDate(iso){if(!iso)return "não determinado";const d=new Date(iso);return Number.isNaN(d.getTime())?iso.slice(11):d.toLocaleTimeString("pt-BR",{hour12:false});}
function duration(start,end){if(!start)return null;const seconds=(new Date(end)-new Date(start))/1000;if(!Number.isFinite(seconds)||seconds<0)return null;return seconds<10?seconds.toFixed(1)+" s":Math.round(seconds)+" s";}
function prob(v){return v===null||v===undefined?"indisponível":Number(v).toFixed(2);}
function showTip(html,event,node){tip.innerHTML=html;tip.style.display="block";const rect=node?node.getBoundingClientRect():null;const px=event&&event.clientX?event.clientX:(rect?rect.right:20),py=event&&event.clientY?event.clientY:(rect?rect.top:20);const tw=tip.offsetWidth,th=tip.offsetHeight;tip.style.left=clamp(px+14,8,window.innerWidth-tw-8)+"px";tip.style.top=clamp(py-th-12,8,window.innerHeight-th-8)+"px";}
function hideTip(){tip.style.display="none";}
function bindTip(node,html){node.setAttribute("tabindex","0");node.addEventListener("mouseenter",function(e){showTip(html,e,node);});node.addEventListener("mousemove",function(e){showTip(html,e,node);});node.addEventListener("mouseleave",hideTip);node.addEventListener("focus",function(e){showTip(html,e,node);});node.addEventListener("blur",hideTip);}
function blockTip(b){const coverage=b.monitored?"Monitorado ("+b.health+" registros de saúde)":"Sem dados de monitoramento";return "<strong>"+fmt(b.start)+"–"+fmt(b.end)+"</strong><br>Episódios confirmados: <strong>"+b.episodes+"</strong><br>Probabilidade máxima de uivo: <strong>"+prob(b.howl)+"</strong><br><span class='muted'>"+coverage+"</span>";}
const kindNames={latido:"Latido",uivo:"Uivo",latido_e_uivo:"Latido e uivo",nao_informado:"Não informado"};
function episodeTip(ep){const kind=ep.kind?(kindNames[ep.kind]||ep.kind):"Não informado (formato antigo)";const association=ep.observations?ep.observations+" observações associadas":"sem observações associadas; ponto posicionado no encerramento";const d=duration(ep.start,ep.end);return "<strong>Episódio #"+ep.id+" · "+kind+"</strong><br>Início aproximado: "+fmtDate(ep.start)+"<br>Fim: "+fmtDate(ep.end)+(d?"<br>Duração aproximada: "+d:"")+"<br>bark_max: <strong>"+prob(ep.bark)+"</strong><br>howl_max (probabilidade): <strong>"+prob(ep.howl)+"</strong><br>rms_max: "+(ep.rms===null?"—":ep.rms.toFixed(1)+" dBFS")+"<br>contraste_max: "+(ep.contrast===null?"—":ep.contrast.toFixed(1)+" dB")+"<br>clipped: "+ep.clipped+" · janelas: "+ep.windows+"<br>Alerta: <strong>"+(ep.alert===null?"não identificado":(ep.alert?"emitido":"suprimido por cooldown"))+"</strong><br><span class='muted'>"+association+"</span>";}
function tickStep(){const target=(view.end-view.start)/8,steps=[10,15,30,60,120,180,360,720];return steps.find(function(s){return s>=target;})||1440;}
function renderGrid(){clear(grid);clear(axis);const step=tickStep(),first=Math.ceil(view.start/step)*step;for(let t=first;t<=view.end+0.001;t+=step){const px=x(t);grid.appendChild(el("line",{x1:px,y1:34,x2:px,y2:svg._axisY||590,stroke:"#e7edf4","stroke-width":1}));axis.appendChild(el("line",{x1:px,y1:(svg._axisY||590),x2:px,y2:(svg._axisY||590)+6,stroke:"#94a3b8"}));text(axis,px,(svg._axisY||590)+25,fmt(t),{"text-anchor":"middle"});}axis.appendChild(el("line",{x1:left,y1:svg._axisY||590,x2:left+plotW,y2:svg._axisY||590,stroke:"#94a3b8"}));}
function renderHeat(){clear(heat);clear(legend);const maxCount=Math.max(1,...data.blocks.map(function(b){return b.episodes;}));text(heat,left-16,heatTop+15,"Episódios",{"class":"row-label","text-anchor":"end"});text(heat,left-16,heatTop+29,"confirmados",{"class":"row-label","text-anchor":"end"});text(heat,left-16,heatTop+rowH+rowGap+15,"Probabilidade máxima",{"class":"row-label","text-anchor":"end"});text(heat,left-16,heatTop+rowH+rowGap+29,"de uivo",{"class":"row-label","text-anchor":"end"});data.blocks.forEach(function(b){const bw=b.end-b.start,px=x(b.start),w=Math.max(0.5,bw/(view.end-view.start)*plotW+0.35);if(b.end<view.start||b.start>view.end)return;for(let row=0;row<2;row++){const isBark=row===0,fill=!b.monitored?"url(#no-data)":(isBark?(b.episodes?color(orange,0.18+0.82*b.episodes/maxCount):"#f1f5f9"):color(purple,b.howl||0));const r=el("rect",{x:px,y:heatTop+row*(rowH+rowGap),width:w,height:rowH,rx:2,fill:fill,"class":"cell","aria-label":fmt(b.start)+" a "+fmt(b.end)+", "+b.episodes+" episódios, probabilidade máxima de uivo "+prob(b.howl)+", "+(b.monitored?"monitorado":"sem monitoramento")});bindTip(r,blockTip(b));heat.appendChild(r);}});
const ly=heatTop+2*rowH+rowGap+31;text(legend,left,ly,"Episódios",{"class":"legend-label"});legend.appendChild(el("rect",{x:left+67,y:ly-11,width:150,height:11,rx:3,fill:"url(#episode-gradient)"}));text(legend,left+67,ly+17,"0",{"class":"legend-label"});text(legend,left+217,ly+17,String(maxCount),{"class":"legend-label","text-anchor":"end"});text(legend,left+275,ly,"Probabilidade máxima de uivo",{"class":"legend-label"});legend.appendChild(el("rect",{x:left+476,y:ly-11,width:150,height:11,rx:3,fill:"url(#howl-gradient)"}));text(legend,left+476,ly+17,"0",{"class":"legend-label"});text(legend,left+626,ly+17,"1",{"class":"legend-label","text-anchor":"end"});legend.appendChild(el("rect",{x:left+660,y:ly-11,width:22,height:11,fill:"url(#no-data)",stroke:"#cbd5e1"}));text(legend,left+690,ly,"Sem monitoramento",{"class":"legend-label"});legend.appendChild(el("rect",{x:left+838,y:ly-11,width:22,height:11,fill:"#f1f5f9",stroke:"#e2e8f0"}));text(legend,left+868,ly,"Zero episódios (monitorado)",{"class":"legend-label"});
text(legend,left,timelineTop-25,"Episódios confirmados · preenchimento = bark_max · anel = howl_max",{"class":"row-label"});legend.appendChild(el("circle",{cx:left+550,cy:timelineTop-30,r:5,fill:orange[2],stroke:purple[3],"stroke-width":2}));text(legend,left+563,timelineTop-25,"probabilidades independentes",{"class":"legend-label"});legend.appendChild(el("circle",{cx:left+795,cy:timelineTop-30,r:5,fill:orange[2],stroke:"#64748b","stroke-width":2}));text(legend,left+808,timelineTop-25,"howl_max indisponível",{"class":"legend-label"});}
function pointGap(){return view.end-view.start>720?9:13;}
function layoutEpisodes(){const visible=data.episodes.filter(function(ep){return ep.minute>=view.start&&ep.minute<=view.end;}).map(function(ep){return {ep:ep,px:x(ep.minute)};}).sort(function(a,b){return a.px-b.px;});const lanes=[],gap=pointGap();visible.forEach(function(item){let lane=lanes.findIndex(function(last){return item.px-last>=gap;});if(lane<0){lane=lanes.length;lanes.push(item.px);}else lanes[lane]=item.px;item.lane=lane;});visibleEpisodes=visible;return Math.max(1,lanes.length);}
function renderPoints(){clear(points);const laneCount=layoutEpisodes(),gap=pointGap(),timelineH=Math.max(145,laneCount*gap+28);svg._axisY=timelineTop+timelineH;svg.setAttribute("viewBox","0 0 "+W+" "+(svg._axisY+62));visibleEpisodes.forEach(function(item){const ep=item.ep,c=el("circle",{cx:item.px,cy:timelineTop+12+item.lane*gap,r:gap===9?4:5,fill:color(orange,ep.bark||0),stroke:ep.howl===null?"#64748b":color(purple,ep.howl),"stroke-width":2,"class":"episode","aria-label":"Episódio "+ep.id+", bark_max "+prob(ep.bark)+", howl_max "+prob(ep.howl)+", alerta "+(ep.alert===null?"não identificado":(ep.alert?"emitido":"suprimido"))});bindTip(c,episodeTip(ep));points.appendChild(c);});if(!visibleEpisodes.length)text(points,left+plotW/2,timelineTop+70,"Nenhum episódio confirmado no intervalo visível",{"text-anchor":"middle","class":"legend-label"});}
function render(){renderHeat();renderPoints();renderGrid();}
function setView(start,end){const span=clamp(end-start,10,1440);start=clamp(start,0,1440-span);view={start:start,end:start+span};render();}
function zoom(factor,center){center=center===undefined?(view.start+view.end)/2:center;const span=clamp((view.end-view.start)*factor,10,1440),ratio=(center-view.start)/(view.end-view.start);setView(center-ratio*span,center+(1-ratio)*span);}
document.getElementById("zoom-in").addEventListener("click",function(){zoom(0.5);});document.getElementById("zoom-out").addEventListener("click",function(){zoom(2);});document.getElementById("reset").addEventListener("click",function(){setView(0,1440);});
svg.addEventListener("wheel",function(e){e.preventDefault();const r=svg.getBoundingClientRect(),px=(e.clientX-r.left)/r.width*W,center=view.start+clamp((px-left)/plotW,0,1)*(view.end-view.start);zoom(e.deltaY>0?1.25:0.8,center);},{passive:false});
svg.addEventListener("pointerdown",function(e){if(e.button!==0)return;drag={x:e.clientX,start:view.start,end:view.end};svg.setPointerCapture(e.pointerId);hideTip();});svg.addEventListener("pointermove",function(e){if(!drag)return;const r=svg.getBoundingClientRect(),dx=(e.clientX-drag.x)/r.width*W,delta=-dx/plotW*(drag.end-drag.start);setView(drag.start+delta,drag.end+delta);});svg.addEventListener("pointerup",function(){drag=null;});svg.addEventListener("pointercancel",function(){drag=null;});
svg.addEventListener("keydown",function(e){if(e.key==="+"||e.key==="=")zoom(0.5);else if(e.key==="-")zoom(2);else if(e.key==="0")setView(0,1440);});svg.setAttribute("tabindex","0");
render();
})();
</script>
</body>
</html>
"""


def main(argv: Sequence[str] | None = None) -> int:
    yesterday = datetime.now().astimezone().date() - timedelta(days=1)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", default="latidos-detector-1.log", help="caminho do log do detector")
    parser.add_argument("--data", dest="day", default=yesterday.isoformat(), help="dia local (AAAA-MM-DD)")
    parser.add_argument("--saida", help="arquivo HTML de saída")
    args = parser.parse_args(argv)
    try:
        target_day = datetime.strptime(args.day, "%Y-%m-%d").date()
    except ValueError as error:
        parser.error(f"--data deve estar em AAAA-MM-DD: {error}")
    output = Path(args.saida) if args.saida else Path(f"painel-{target_day.isoformat()}.html")
    dashboard = load_dashboard(args.log, target_day)
    output.write_text(render_html(dashboard, args.log), encoding="utf-8")
    print(f"Dia local: {target_day.strftime('%d/%m/%Y')}")
    print(f"Episódios confirmados encerrados: {len(dashboard.episodes)}")
    print(f"Alertas emitidos: {dashboard.alerts_emitted}")
    print(f"Eventos com alerta suprimido: {dashboard.alerts_suppressed}")
    print(f"Observações: {dashboard.observation_count}")
    print(f"Observações fora dos episódios reconstruídos: {dashboard.unassociated_observations}")
    print(f"Registros de saúde: {dashboard.health_record_count}")
    print(f"Episódios sem observações associadas: {dashboard.episodes_without_observations}")
    print(f"Encerramentos sem confirmação associada: {dashboard.closures_without_confirmation}")
    print(f"Painel: {output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
