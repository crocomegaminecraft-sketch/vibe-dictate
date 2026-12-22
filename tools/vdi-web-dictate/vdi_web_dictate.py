"""Диктовка через браузер для VDI, где нативным приложениям микрофон недоступен.

Браузер держит микрофон (getUserMedia) и присылает WAV 16 кГц mono на локальный
сервер. Сервер вызывает transcribe() (СЕЙЧАС ЗАГЛУШКА) и вставляет текст
в активное окно через буфер обмена и Ctrl+V.

Нужен только Python 3.8+, без сторонних пакетов. Запуск: py vdi_web_dictate.py
"""

import array
import ctypes
import io
import json
import queue
import sys
import threading
import time
import wave
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ============================== НАСТРОЙКИ ==============================

# Подключение к STT. Заглушка их не использует, они нужны для transcribe().
STT_URL = "https://stt.example.internal/v1/audio/transcriptions"
STT_API_KEY = ""
MODEL = "whisper-1"
LANGUAGE = "ru"

# Глобальная клавиша push-to-talk: удерживать, говорить, отпустить.
# Коды: https://learn.microsoft.com/windows/win32/inputdev/virtual-key-codes
HOTKEY_NAME = "F8"
HOTKEY_VK = 0x77

# Браузер запоминает разрешение на микрофон для адреса вместе с портом.
PORT = 8765

# Сколько ждать перехода в другое окно, если в фокусе сама страница диктовки.
FOCUS_WAIT_SECONDS = 15


# ================================= STT =================================

def transcribe(wav_bytes: bytes) -> str:
    """WAV (16 кГц, mono, PCM16) -> текст. ЗАГЛУШКА: заменить на вызов STT.

    Любое исключение отсюда будет показано на странице и в консоли.
    """
    return f"[заглушка STT: {len(wav_bytes)} байт]"

    # Пример для OpenAI-совместимого сервера. Удалите return выше и
    # раскомментируйте:
    #
    # import urllib.request
    # import uuid
    # boundary = uuid.uuid4().hex
    # body = b""
    # fields = {"model": MODEL, "language": LANGUAGE, "response_format": "json"}
    # for name, value in fields.items():
    #     body += (
    #         f"--{boundary}\r\n"
    #         f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
    #         f"{value}\r\n"
    #     ).encode("utf-8")
    # body += (
    #     f"--{boundary}\r\n"
    #     'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
    #     "Content-Type: audio/wav\r\n\r\n"
    # ).encode("utf-8") + wav_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    # headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    # if STT_API_KEY:
    #     headers["Authorization"] = f"Bearer {STT_API_KEY}"
    # request = urllib.request.Request(STT_URL, data=body, headers=headers)
    # # ProxyHandler({}) отключает системный прокси: внутренний сервер обычно
    # # доступен напрямую. Если нужен прокси, уберите этот аргумент.
    # opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    # with opener.open(request, timeout=60) as response:
    #     return json.loads(response.read().decode("utf-8"))["text"].strip()


# =============================== WINDOWS ===============================

IS_WINDOWS = sys.platform == "win32"
PAGE_TITLE = "VDI Web Dictate"

if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG), ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class INPUTUNION(ctypes.Union):
        # MOUSEINPUT не используется, но задаёт размер: SendInput проверяет cbSize.
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", INPUTUNION)]

    # Без явных типов ctypes обрезает 64-битные дескрипторы до 32 бит.
    def _declare(dll, name, restype, *argtypes):
        func = getattr(dll, name)
        func.restype = restype
        func.argtypes = argtypes

    _declare(user32, "RegisterHotKey", wintypes.BOOL,
             wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    _declare(user32, "GetMessageW", ctypes.c_int,
             ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
    _declare(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
    _declare(user32, "GetForegroundWindow", wintypes.HWND)
    _declare(user32, "GetWindowTextW", ctypes.c_int,
             wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    _declare(user32, "GetClassNameW", ctypes.c_int,
             wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    _declare(user32, "CreateWindowExW", wintypes.HWND,
             wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
             ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
             wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
    _declare(user32, "DestroyWindow", wintypes.BOOL, wintypes.HWND)
    _declare(user32, "OpenClipboard", wintypes.BOOL, wintypes.HWND)
    _declare(user32, "EmptyClipboard", wintypes.BOOL)
    _declare(user32, "SetClipboardData", wintypes.HANDLE, wintypes.UINT, wintypes.HANDLE)
    _declare(user32, "CloseClipboard", wintypes.BOOL)
    _declare(user32, "MapVirtualKeyW", wintypes.UINT, wintypes.UINT, wintypes.UINT)
    _declare(user32, "SendInput", wintypes.UINT,
             wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    _declare(kernel32, "GlobalAlloc", wintypes.HGLOBAL, wintypes.UINT, ctypes.c_size_t)
    _declare(kernel32, "GlobalLock", wintypes.LPVOID, wintypes.HGLOBAL)
    _declare(kernel32, "GlobalUnlock", wintypes.BOOL, wintypes.HGLOBAL)
    _declare(kernel32, "GlobalFree", wintypes.HGLOBAL, wintypes.HGLOBAL)

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    HWND_MESSAGE = wintypes.HWND(-3)
    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    MOD_NOREPEAT = 0x4000
    WM_HOTKEY = 0x0312
    VK_CONTROL = 0x11
    VK_V = 0x56
    MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, Win

    # Сюда вставлять нечего: рабочий стол, панель задач, переключатель Alt+Tab.
    SHELL_CLASSES = {
        "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "MultitaskingViewFrame",
        "XamlExplorerHostIslandWindow", "TaskSwitcherWnd", "ForegroundStaging",
        "Progman", "WorkerW", "#32769",
    }

    def _key_down(vk):
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)

    def _window_text(hwnd):
        buffer = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buffer, len(buffer))
        return buffer.value

    def _window_class(hwnd):
        buffer = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buffer, len(buffer))
        return buffer.value

    def set_clipboard_text(text):
        # EmptyClipboard назначает владельцем окно из OpenClipboard. Без окна
        # SetClipboardData по документации может завершиться ошибкой.
        owner = user32.CreateWindowExW(
            0, "STATIC", None, 0, 0, 0, 0, 0, HWND_MESSAGE, None, None, None)
        if not owner:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # Буфер может кратковременно держать другой процесс, в том числе
            # агент VMware, который синхронизирует его с хостом.
            for _ in range(20):
                if user32.OpenClipboard(owner):
                    break
                time.sleep(0.05)
            else:
                raise OSError("буфер обмена занят другим приложением")
            try:
                if not user32.EmptyClipboard():
                    raise ctypes.WinError(ctypes.get_last_error())
                data = text.replace("\r\n", "\n").replace("\n", "\r\n")
                raw = data.encode("utf-16-le", "replace") + b"\0\0"
                handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
                if not handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                pointer = kernel32.GlobalLock(handle)
                if not pointer:
                    error = ctypes.get_last_error()
                    kernel32.GlobalFree(handle)
                    raise ctypes.WinError(error)
                ctypes.memmove(pointer, raw, len(raw))
                kernel32.GlobalUnlock(handle)
                # После успеха память принадлежит системе, освобождать её нельзя.
                if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                    error = ctypes.get_last_error()
                    kernel32.GlobalFree(handle)
                    raise ctypes.WinError(error)
            finally:
                user32.CloseClipboard()
        finally:
            user32.DestroyWindow(owner)

    def send_ctrl_v():
        deadline = time.monotonic() + 2
        while any(_key_down(vk) for vk in MODIFIER_VKS) and time.monotonic() < deadline:
            time.sleep(0.02)
        keys = [(VK_CONTROL, 0), (VK_V, 0),
                (VK_V, KEYEVENTF_KEYUP), (VK_CONTROL, KEYEVENTF_KEYUP)]
        events = (INPUT * len(keys))()
        for event, (vk, flags) in zip(events, keys):
            event.type = INPUT_KEYBOARD
            event.u.ki = KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
        sent = user32.SendInput(len(events), events, ctypes.sizeof(INPUT))
        if sent != len(events):
            raise OSError(f"SendInput отправил {sent} из {len(events)} событий, "
                          f"код ошибки {ctypes.get_last_error()}")

    def wait_for_target_window(on_wait):
        """Ждёт, пока в фокусе не окажется обычное окно, а не наша страница."""
        deadline = time.monotonic() + FOCUS_WAIT_SECONDS
        notified = False
        candidate, since = None, 0.0
        while True:
            now = time.monotonic()
            hwnd = user32.GetForegroundWindow()
            title = _window_text(hwnd) if hwnd else ""
            if not hwnd or PAGE_TITLE in title or _window_class(hwnd) in SHELL_CLASSES:
                candidate = None
                if not notified:
                    notified = True
                    on_wait()
            elif hwnd != candidate:
                candidate, since = hwnd, now
            # После переключения окну нужно время, чтобы вернуть фокус полю ввода.
            elif not notified or now - since >= 0.4:
                return title or "без заголовка"
            if now >= deadline:
                return None
            time.sleep(0.05)

    def hotkey_loop():
        if not user32.RegisterHotKey(None, 1, MOD_NOREPEAT, HOTKEY_VK):
            print(f"[!] Клавиша {HOTKEY_NAME} занята другой программой. Закройте её "
                  "или смените HOTKEY_VK. Кнопка и пробел на странице работают.")
            return
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message != WM_HOTKEY:
                continue
            if not hub.send("start"):
                print(f"[!] {HOTKEY_NAME}: страница не открыта, откройте {page_url()}")
                continue
            while _key_down(HOTKEY_VK):
                time.sleep(0.01)
            hub.send("stop")


paste_lock = threading.Lock()


def paste_text(text):
    """Вставляет текст в активное окно и сообщает странице, что получилось."""
    if not IS_WINDOWS:
        print(f"[вставка доступна только в Windows] {text}")
        hub.send("paste", state="error", message="Вставка работает только в Windows.")
        return
    try:
        with paste_lock:
            target = wait_for_target_window(lambda: hub.send(
                "paste", state="waiting",
                message="Переключитесь в окно, куда вставить текст "
                        f"(жду {FOCUS_WAIT_SECONDS} с)."))
            set_clipboard_text(text)
            if target is None:
                hub.send("paste", state="error",
                         message="Окно не выбрано. Текст в буфере обмена, "
                                 "вставьте его через Ctrl+V.")
                return
            send_ctrl_v()
        print(f"[вставка] Ctrl+V отправлен в окно «{target}»")
        hub.send("paste", state="done", message=f"Ctrl+V отправлен в окно «{target}».")
    except Exception as error:
        print(f"[!] Не удалось вставить текст: {error}")
        hub.send("paste", state="error", message=f"Не удалось вставить текст: {error}")


# =============================== СЕРВЕР ================================

class Hub:
    """Команды странице через Server-Sent Events.

    Активна только последняя открытая вкладка, иначе две вкладки записали бы
    и вставили один и тот же текст дважды.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._client = None

    def connect(self):
        client = queue.Queue()
        with self._lock:
            if self._client is not None:
                self._client.put({"type": "replaced"})
            self._client = client
        return client

    def disconnect(self, client):
        with self._lock:
            if self._client is client:
                self._client = None

    def send(self, event_type, **fields):
        with self._lock:
            if self._client is None:
                return False
            self._client.put({"type": event_type, **fields})
            return True


hub = Hub()


def page_url():
    return f"http://127.0.0.1:{PORT}/"


def describe_wav(wav_bytes):
    """Длительность и пиковый уровень: тишина означает, что микрофон не пишет."""
    with wave.open(io.BytesIO(wav_bytes)) as wav:
        if (wav.getnchannels(), wav.getsampwidth()) != (1, 2):
            raise ValueError("ожидается mono PCM16")
        samples = array.array("h", wav.readframes(wav.getnframes()))
        seconds = len(samples) / wav.getframerate()
    peak = max(max(samples), -min(samples)) if samples else 0
    return round(seconds, 2), round(peak * 100 / 32768, 1)


class Handler(BaseHTTPRequestHandler):
    MAX_BODY = 64 * 1024 * 1024

    def log_message(self, *args):
        pass

    def _reply(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _reply_json(self, status, **fields):
        body = json.dumps(fields, ensure_ascii=False).encode("utf-8")
        self._reply(status, body, "application/json; charset=utf-8")

    def _is_own_page(self, origin_required):
        # Иначе любой открытый сайт мог бы слать сюда запросы и вставлять текст.
        host = f"127.0.0.1:{PORT}"
        origin = self.headers.get("Origin")
        if self.headers.get("Host") == host and (
                origin == f"http://{host}" or (origin is None and not origin_required)):
            return True
        self._reply_json(403, error=f"Откройте страницу по адресу {page_url()}")
        return False

    def do_GET(self):
        if not self._is_own_page(origin_required=False):
            return
        if self.path == "/":
            page = PAGE.replace("{{TITLE}}", PAGE_TITLE).replace("{{HOTKEY}}", HOTKEY_NAME)
            self._reply(200, page.encode("utf-8"), "text/html; charset=utf-8")
        elif self.path == "/worklet.js":
            self._reply(200, WORKLET.encode("utf-8"), "text/javascript; charset=utf-8")
        elif self.path == "/events":
            self._stream_events()
        else:
            self._reply_json(404, error="Нет такой страницы")

    def _stream_events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        client = hub.connect()
        try:
            self.wfile.write(b": connected\n\n")
            while True:
                try:
                    event = client.get(timeout=5)
                except queue.Empty:
                    # Запись в закрытое соединение выявляет закрытую вкладку.
                    self.wfile.write(b": ping\n\n")
                    continue
                self.wfile.write(
                    f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8"))
                if event["type"] == "replaced":
                    return
        except OSError:
            pass
        finally:
            hub.disconnect(client)

    def do_POST(self):
        if not self._is_own_page(origin_required=True):
            return
        if self.path != "/audio":
            self._reply_json(404, error="Нет такой страницы")
            return
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= self.MAX_BODY:
            self._reply_json(413, error="Запись пустая или слишком длинная")
            return
        wav_bytes = self.rfile.read(length)
        try:
            seconds, peak = describe_wav(wav_bytes)
        except (wave.Error, EOFError, ValueError) as error:
            self._reply_json(400, error=f"Не удалось прочитать WAV: {error}")
            return
        print(f"[аудио] {seconds} с, {len(wav_bytes)} байт, пик {peak}%")
        try:
            text = transcribe(wav_bytes)
        except Exception as error:
            print(f"[!] Ошибка STT: {error}")
            self._reply_json(502, error=f"Ошибка STT: {error}")
            return
        print(f"[текст] {text}")
        self._reply_json(200, text=text, seconds=seconds, peak=peak, bytes=len(wav_bytes))
        if text:
            threading.Thread(target=paste_text, args=(text,), daemon=True).start()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # В Windows SO_REUSEADDR позволил бы двум копиям скрипта занять один порт.
    allow_reuse_address = not IS_WINDOWS


# ============================== СТРАНИЦА ===============================

# Запись идёт в аудиопотоке, поэтому не тормозит, когда вкладка в фоне.
WORKLET = r"""
class Recorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.recording = false;
    this.chunks = [];
    this.peak = 0;
    this.blocks = 0;
    this.port.onmessage = ({ data }) => {
      if (data === 'start') {
        this.chunks = [];
        this.recording = true;
      } else if (data === 'stop' && this.recording) {
        this.recording = false;
        this.port.postMessage({ chunks: this.chunks });
        this.chunks = [];
      }
    };
  }
  process(inputs) {
    const channel = inputs[0][0];
    if (channel) {
      if (this.recording) this.chunks.push(channel.slice());
      for (const sample of channel) this.peak = Math.max(this.peak, Math.abs(sample));
    }
    if (++this.blocks % 24 === 0) {
      this.port.postMessage({ peak: this.peak });
      this.peak = 0;
    }
    return true;
  }
}
registerProcessor('recorder', Recorder);
"""

PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<link rel="icon" href="data:,">
<style>
  :root { color-scheme: light dark; }
  body { font: 16px/1.5 "Segoe UI", system-ui, sans-serif; max-width: 640px;
         margin: 40px auto; padding: 0 20px; }
  h1 { font-size: 24px; margin: 0 0 4px; }
  button { font: inherit; font-weight: 600; padding: 14px 22px; border-radius: 8px;
           border: 1px solid #1f6feb; background: #1f6feb; color: #fff; cursor: pointer;
           touch-action: none; user-select: none; }
  button:disabled { opacity: .5; cursor: default; }
  button.recording { background: #c62828; border-color: #c62828; }
  .row { display: flex; gap: 12px; flex-wrap: wrap; margin: 24px 0 16px; }
  meter { width: 100%; height: 18px; }
  #status { min-height: 48px; margin: 16px 0; }
  #status.error { color: #d32f2f; }
  #text { white-space: pre-wrap; overflow-wrap: anywhere; border: 1px solid #8886;
          border-radius: 8px; padding: 12px; min-height: 24px; }
  audio { width: 100%; margin-top: 12px; }
  .muted { opacity: .75; font-size: 14px; }
</style>
</head>
<body>
<h1>Диктовка через браузер</h1>
<p>Не закрывайте вкладку. В любом окне удерживайте <b>{{HOTKEY}}</b>, говорите и отпустите.</p>

<div class="row">
  <button id="enable">Включить микрофон</button>
  <button id="talk" disabled>Удерживайте и говорите (пробел)</button>
</div>

<label for="level" class="muted">Уровень микрофона</label>
<meter id="level" min="0" max="1" value="0"></meter>
<div id="device" class="muted"></div>

<div id="status" role="status">Нажмите «Включить микрофон» и разрешите доступ.</div>

<div class="muted">Последний результат</div>
<div id="text"></div>
<div id="info" class="muted"></div>
<audio id="player" controls hidden></audio>

<script>
const $ = id => document.getElementById(id);
const RATE = 16000;
let stream = null, context = null, recorder = null, recording = false;

function status(message, isError = false) {
  $('status').textContent = message;
  $('status').className = isError ? 'error' : '';
}

const MIC_ERRORS = {
  NotAllowedError: 'Доступ к микрофону запрещён. Разрешите его в настройках сайта (значок слева от адреса) или проверьте политику браузера.',
  NotFoundError: 'Браузер не видит микрофон.',
  NotReadableError: 'Микрофон занят или не открывается.',
};

async function enableMic() {
  $('enable').disabled = true;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    context = new AudioContext();
    await context.audioWorklet.addModule('/worklet.js');
    await context.resume();
    recorder = new AudioWorkletNode(context, 'recorder', {
      numberOfOutputs: 1, channelCount: 1, channelCountMode: 'explicit',
    });
    recorder.port.onmessage = ({ data }) => {
      if (data.chunks) upload(data.chunks);
      else $('level').value = data.peak;
    };
    context.createMediaStreamSource(stream).connect(recorder);
    // Узел молчит, но без пути к выходу браузер может его не вызывать.
    recorder.connect(context.destination);
    const track = stream.getAudioTracks()[0];
    $('device').textContent = `${track.label || 'Микрофон'}, ${context.sampleRate} Гц`;
    track.onended = () => {
      disableMic();
      status('Микрофон отключился. Включите его снова.', true);
    };
    $('talk').disabled = false;
    status('Микрофон включён. Можно говорить.');
  } catch (error) {
    disableMic();
    status(`${MIC_ERRORS[error.name] || 'Не удалось включить микрофон.'} (${error.name}: ${error.message})`, true);
  }
}

function disableMic() {
  if (stream) stream.getTracks().forEach(track => track.stop());
  if (context) context.close();
  stream = context = recorder = null;
  setRecording(false);
  $('level').value = 0;
  $('talk').disabled = true;
  $('enable').disabled = false;
}

function setRecording(on) {
  recording = on;
  $('talk').classList.toggle('recording', on);
}

function start() {
  if (recording) return;
  if (!recorder) return status('Сначала включите микрофон.', true);
  recorder.port.postMessage('start');
  setRecording(true);
  status('Идёт запись…');
}

function stop() {
  if (!recording) return;
  recorder.port.postMessage('stop');
  setRecording(false);
  status('Обрабатываю…');
}

// Частоту микрофона выбирает система, поэтому приводим её к 16 кГц здесь.
async function toWav(chunks, sourceRate) {
  const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const offline = new OfflineAudioContext(1, Math.ceil(total * RATE / sourceRate), RATE);
  const buffer = offline.createBuffer(1, total, sourceRate);
  let position = 0;
  for (const chunk of chunks) {
    buffer.copyToChannel(chunk, 0, position);
    position += chunk.length;
  }
  const source = offline.createBufferSource();
  source.buffer = buffer;
  source.connect(offline.destination);
  source.start();
  const samples = (await offline.startRendering()).getChannelData(0);

  const view = new DataView(new ArrayBuffer(44 + samples.length * 2));
  const ascii = (offset, value) =>
    [...value].forEach((char, i) => view.setUint8(offset + i, char.charCodeAt(0)));
  ascii(0, 'RIFF');
  view.setUint32(4, 36 + samples.length * 2, true);
  ascii(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, RATE, true);
  view.setUint32(28, RATE * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ascii(36, 'data');
  view.setUint32(40, samples.length * 2, true);
  samples.forEach((sample, i) => {
    const clamped = Math.max(-1, Math.min(1, sample));
    view.setInt16(44 + i * 2, clamped * 32767, true);
  });
  return new Blob([view], { type: 'audio/wav' });
}

async function upload(chunks) {
  try {
    const rate = context.sampleRate;
    if (chunks.length * 128 < rate * 0.2) {
      return status('Слишком короткая запись. Удерживайте клавишу, пока говорите.', true);
    }
    const wav = await toWav(chunks, rate);
    URL.revokeObjectURL($('player').src);
    $('player').src = URL.createObjectURL(wav);
    $('player').hidden = false;
    const response = await fetch('/audio', { method: 'POST', body: wav });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    $('text').textContent = result.text;
    $('info').textContent = `${result.seconds} с, ${result.bytes} байт, пик ${result.peak}%`
      + (result.peak < 1 ? '. Почти тишина, проверьте микрофон.' : '');
    if (!result.text) status('STT вернул пустой текст, вставлять нечего.', true);
  } catch (error) {
    status(error instanceof TypeError ? 'Скрипт не отвечает. Проверьте, что он запущен.' : error.message, true);
  }
}

function connect() {
  const events = new EventSource('/events');
  events.onmessage = ({ data }) => {
    const event = JSON.parse(data);
    if (event.type === 'start') start();
    else if (event.type === 'stop') stop();
    else if (event.type === 'paste') status(event.message, event.state === 'error');
    else if (event.type === 'replaced') {
      events.close();
      disableMic();
      $('enable').disabled = true;
      status('Диктовка открыта в другой вкладке. Эту можно закрыть.', true);
    }
  };
  events.onerror = () => {
    if (!recording) status('Нет связи со скриптом. Переподключаюсь…', true);
    if (events.readyState === EventSource.CLOSED) setTimeout(connect, 2000);
  };
  let opened = false;
  events.onopen = () => {
    if (opened) status(recorder ? 'Связь восстановлена. Можно говорить.' : 'Связь восстановлена. Включите микрофон.');
    opened = true;
  };
}

$('enable').onclick = enableMic;
$('talk').onpointerdown = event => {
  $('talk').setPointerCapture(event.pointerId);
  start();
};
$('talk').onpointerup = $('talk').onpointercancel = stop;
// Если страница теряет фокус при зажатом пробеле, keyup сюда уже не придёт.
let spaceHeld = false;
addEventListener('blur', () => { if (spaceHeld) { spaceHeld = false; stop(); } });
addEventListener('keydown', event => {
  // Пока микрофон выключен, пробел должен нажимать кнопку «Включить».
  if (event.code !== 'Space' || !recorder) return;
  event.preventDefault();
  if (!event.repeat) { spaceHeld = true; start(); }
});
addEventListener('keyup', event => {
  if (event.code !== 'Space' || !recorder) return;
  event.preventDefault();
  spaceHeld = false;
  stop();
});
connect();
</script>
</body>
</html>
"""


# ================================ ЗАПУСК ===============================

def main():
    # Консоль с кодовой страницей cp866/cp1251 не должна ронять скрипт на «…» и emoji.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(errors="replace")
    try:
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError as error:
        sys.exit(f"Порт {PORT} недоступен ({error}). Возможно, скрипт уже запущен. "
                 "Закройте его или смените PORT.")
    if IS_WINDOWS:
        threading.Thread(target=hotkey_loop, daemon=True).start()
    print(f"Страница: {page_url()}")
    print(f"Удерживайте {HOTKEY_NAME} в любом окне. Ctrl+C завершает работу.")
    webbrowser.open(page_url())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
