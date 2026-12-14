import json
import re
import socket
import subprocess
import time
import signal
import uuid
from datetime import datetime, timezone

# --- CONFIGURAÇÕES ---
SERVER = "irc.chat.twitch.tv"
PORT = 6667
NICK = "justinfan12345"  # Login anônimo do IRC
CHANNEL = "#snopey"      # Canal a ser gravado (com #)
STREAMER_NAME = CHANNEL.replace("#", "")

# Limite máximo de segurança em segundos (4h25m = 15900s)
TEMPO_LIMITE_MAXIMO = 15900

rodando = True

def tratar_cancelamento(signum, frame):
    """Detecta quando o GitHub Actions manda o sinal de parada e salva o arquivo."""
    global rodando
    print("\n[!] Sinal de interrupção recebido. Salvando o chat gravado até agora...", flush=True)
    rodando = False

signal.signal(signal.SIGINT, tratar_cancelamento)
signal.signal(signal.SIGTERM, tratar_cancelamento)

def verificar_se_esta_ao_vivo(streamer):
    """Verifica se o canal ainda está online usando o streamlink"""
    try:
        cmd = ["streamlink", "--json", f"twitch.tv/{streamer}"]
        resultado = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if resultado.returncode == 0:
            dados = json.loads(resultado.stdout)
            if dados and "streams" in dados and dados["streams"]:
                return True
    except Exception:
        return True
    return False

def parse_irc_tags(tag_str):
    tags = {}
    if not tag_str:
        return tags
    for item in tag_str.split(";"):
        if "=" in item:
            k, v = item.split("=", 1)
            tags[k] = v if v else None
    return tags

def parse_badges(badges_str):
    """Converte 'subscriber/12,premium/1' no formato [{"_id": "subscriber", "version": "12"}]"""
    badges = []
    if not badges_str:
        return badges
    for b in badges_str.split(","):
        if "/" in b:
            b_id, b_ver = b.split("/", 1)
            badges.append({"_id": b_id, "version": b_ver})
    return badges

def parse_emotes_e_fragmentos(mensagem, emotes_str):
    """Converte a tag emotes do IRC (ex: '25:0-4,12-16') em fragments e emoticons do TwitchDownloader"""
    emoticons = []
    if emotes_str:
        for grupo in emotes_str.split("/"):
            if ":" in grupo:
                emote_id, posicoes = grupo.split(":", 1)
                for pos in posicoes.split(","):
                    if "-" in pos:
                        inicio, fim = pos.split("-", 1)
                        emoticons.append({
                            "_id": emote_id,
                            "begin": int(inicio),
                            "end": int(fim) + 1
                        })

    emoticons.sort(key=lambda x: x["begin"])

    if not emoticons:
        return [{"text": mensagem, "emoticon": None}], []

    fragments = []
    cursor = 0
    for em in emoticons:
        if em["begin"] > cursor:
            fragments.append({
                "text": mensagem[cursor:em["begin"]],
                "emoticon": None
            })
        fragments.append({
            "text": mensagem[em["begin"]:em["end"]],
            "emoticon": {"emoticon_id": em["_id"]}
        })
        cursor = em["end"]

    if cursor < len(mensagem):
        fragments.append({
            "text": mensagem[cursor:],
            "emoticon": None
        })

    return fragments, emoticons

def extrair_dados_irc(linha):
    tags = {}
    if linha.startswith("@"):
        partes = linha.split(" ", 2)
        tags_raw = partes[0][1:]
        tags = parse_irc_tags(tags_raw)
        resto = partes[1] + " " + partes[2] if len(partes) > 2 else ""
    else:
        resto = linha

    match = re.search(r"^:(\w+)!\w+@\w+\.tmi\.twitch\.tv PRIVMSG #[^\s]+ :(.*)$", resto)
    if match:
        login_name = match.group(1).lower()
        mensagem = match.group(2).strip()
        display_name = tags.get("display-name") or login_name
        user_id = tags.get("user-id") or "0"
        room_id = tags.get("room-id") or "0"
        msg_id = tags.get("id") or str(uuid.uuid4())
        user_color = tags.get("color")  # Pode ser None se o usuário não escolheu cor
        badges = parse_badges(tags.get("badges"))
        fragments, emoticons = parse_emotes_e_fragmentos(mensagem, tags.get("emotes"))
        bits = int(tags.get("bits") or 0)

        return {
            "msg_id": msg_id,
            "room_id": room_id,
            "user_id": user_id,
            "login_name": login_name,
            "display_name": display_name,
            "user_color": user_color,
            "badges": badges,
            "mensagem": mensagem,
            "fragments": fragments,
            "emoticons": emoticons,
            "bits": bits
        }
    return None

def salvar_json(nome_arquivo, comments, inicio_iso, duracao_segundos, channel_id, video_id):
    agora_iso = datetime.now(timezone.utc).isoformat()
    payload = {
        "FileInfo": {
            "Version": {
                "Major": 1,
                "Minor": 3,
                "Patch": 1
            },
            "CreatedAt": agora_iso,
            "UpdatedAt": "0001-01-01T00:00:00"
        },
        "streamer": {
            "name": STREAMER_NAME,
            "id": int(channel_id) if str(channel_id).isdigit() else 0
        },
        "video": {
            "title": f"Live {STREAMER_NAME} - {inicio_iso}",
            "description": None,
            "id": str(video_id),
            "created_at": inicio_iso,
            "start": 0,
            "end": int(duracao_segundos),
            "length": int(duracao_segundos),
            "viewCount": 0,
            "game": "",
            "chapters": []
        },
        "comments": comments,
        "embeddedData": None
    }
    with open(nome_arquivo, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)

def monitorar_e_gravar():
    data_inicio_str = datetime.now().strftime("%d-%m-%Y_%H-%M")
    inicio_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    nome_arquivo = f"chat_twitch_{data_inicio_str}.json"
    video_id = datetime.now().strftime("%Y%m%d%H%M")
    channel_id = "0"

    print(f"[!] Conectando ao chat de {CHANNEL} -> {nome_arquivo}", flush=True)

    sock = socket.socket()
    sock.connect((SERVER, PORT))
    sock.settimeout(1.0)

    sock.send("CAP REQ :twitch.tv/tags twitch.tv/commands\r\n".encode("utf-8"))
    sock.send(f"NICK {NICK}\r\n".encode("utf-8"))
    sock.send(f"JOIN {CHANNEL}\r\n".encode("utf-8"))

    comments = []
    buffer = ""
    start_time = time.time()
    ultima_verificacao = time.time()
    ultimo_salvamento = time.time()

    # Cria o arquivo inicial imediatamente no formato TwitchDownloader
    salvar_json(nome_arquivo, comments, inicio_iso, 0, channel_id, video_id)

    try:
        while rodando:
            tempo_atual = time.time()
            duracao_atual = tempo_atual - start_time

            if duracao_atual >= TEMPO_LIMITE_MAXIMO:
                print("\n[!] Limite máximo de tempo atingido. Salvando e encerrando...", flush=True)
                break

            if tempo_atual - ultimo_salvamento >= 30:
                ultimo_salvamento = tempo_atual
                salvar_json(nome_arquivo, comments, inicio_iso, duracao_atual, channel_id, video_id)

            if tempo_atual - ultima_verificacao >= 90:
                ultima_verificacao = tempo_atual
                if not verificar_se_esta_ao_vivo(STREAMER_NAME):
                    print("\n[!] A live foi encerrada pelo streamer. Encerrando gravação...", flush=True)
                    break

            try:
                dados = sock.recv(2048).decode("utf-8", errors="ignore")
                if not dados:
                    break

                buffer += dados
                linhas = buffer.split("\r\n")
                buffer = linhas.pop()

                for linha in linhas:
                    if not linha:
                        continue

                    if linha.startswith("PING"):
                        sock.send("PONG :tmi.twitch.tv\r\n".encode("utf-8"))
                        continue

                    # Captura o room-id oficial do canal no ROOMSTATE
                    if "ROOMSTATE" in linha and "room-id=" in linha:
                        m_room = re.search(r"room-id=(\d+)", linha)
                        if m_room:
                            channel_id = m_room.group(1)
                        continue

                    info = extrair_dados_irc(linha)

                    if info and info["mensagem"]:
                        if channel_id == "0" and info["room_id"] != "0":
                            channel_id = info["room_id"]

                        offset_segundos = int(round(time.time() - start_time))
                        data_atual = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

                        comentario = {
                            "_id": info["msg_id"],
                            "created_at": data_atual,
                            "channel_id": str(channel_id),
                            "content_type": "video",
                            "content_id": str(video_id),
                            "content_offset_seconds": offset_segundos,
                            "commenter": {
                                "display_name": info["display_name"],
                                "_id": str(info["user_id"]),
                                "name": info["login_name"],
                                "bio": None,
                                "created_at": data_atual,
                                "updated_at": data_atual,
                                "logo": ""
                            },
                            "message": {
                                "body": info["mensagem"],
                                "bits_spent": info["bits"],
                                "fragments": info["fragments"],
                                "user_badges": info["badges"],
                                "user_color": info["user_color"],
                                "emoticons": info["emoticons"]
                            }
                        }

                        comments.append(comentario)
                        print(f"[{offset_segundos}s] {info['display_name']}: {info['mensagem']}", flush=True)

            except socket.timeout:
                continue

    finally:
        duracao_final = time.time() - start_time
        salvar_json(nome_arquivo, comments, inicio_iso, duracao_final, channel_id, video_id)
        try:
            sock.close()
        except Exception:
            pass
        print(f"\n[OK] Chat salvo em {nome_arquivo} ({len(comments)} mensagens).", flush=True)

if __name__ == "__main__":
    monitorar_e_gravar()
