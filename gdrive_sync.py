#!/usr/bin/env python3
"""Drive Sync : Google Drive à la demande sur Ubuntu (interface GTK, moteur rclone)."""
import urllib.request
import hashlib
import tempfile
import configparser, io, json, os, re, shutil, subprocess, sys, threading, time, traceback
from pathlib import Path
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import Gdk, Gtk, GLib, Gio, AyatanaAppIndicator3 as Indicator

REMOTE = "drivesync"
MAX = 4
CONF = Path.home() / ".config/drive-sync"
CONF.mkdir(parents=True, exist_ok=True)
CONF.chmod(0o700)  # réglages et journal privés
CFG, LOG = CONF / "config.json", CONF / "drive-sync.log"
# rclone fourni par le paquet, et copie personnelle (modifiable sans mot de passe)
BUNDLED = Path("/usr/lib/drive-sync/rclone")
RCLONE = Path.home() / ".local/share/drive-sync/rclone"

def private_log():
    LOG.touch(mode=0o600, exist_ok=True)
    LOG.chmod(0o600)

def version(binary):
    try:
        out = subprocess.run([str(binary), "version"], capture_output=True, text=True, timeout=30)
        return out.stdout.split()[1].lstrip("v")
    except (OSError, IndexError, subprocess.TimeoutExpired):
        return ""

def number(v):
    return tuple(int(n) for n in v.split("-")[0].split(".") if n.isdigit())

def newer_rclone(output, current):
    """Version annoncée par « rclone selfupdate --check » si elle est plus récente, sinon ""."""
    found = re.search(r"^latest:\s+v?(\d+(?:\.\d+)+)", output, re.M)
    return found[1] if found and current and number(found[1]) > number(current) else ""

def prepare_rclone():
    """Copie le rclone du paquet s'il manque, est cassé ou est plus récent."""
    mine = version(RCLONE)
    if not mine or number(version(BUNDLED)) > number(mine):
        RCLONE.parent.mkdir(parents=True, exist_ok=True)
        tmp = RCLONE.with_name("rclone.tmp")
        shutil.copy(BUNDLED, tmp)
        tmp.chmod(0o755)
        os.replace(tmp, RCLONE)

CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "rclone"

def sock(remote):
    return str(Path(os.environ.get("XDG_RUNTIME_DIR") or CONF) / f"drive-sync-{remote}.sock")

def rc(remote, command):
    """Interroge le montage en cours ; None s'il ne répond pas."""
    try:
        r = subprocess.run([str(RCLONE), "rc", "--unix-socket", sock(remote), command],
                           capture_output=True, text=True, timeout=5)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None

def dirty(remote):
    """Fichiers du cache modifiés mais pas encore envoyés."""
    base, names = CACHE / "vfsMeta" / remote, []
    for root, _, files in os.walk(base):
        for name in files:
            try:
                p = Path(root, name)
                if json.loads(p.read_text()).get("Dirty"):
                    names.append(str(p.relative_to(base)))
            except (OSError, ValueError, AttributeError):
                pass
    return names

def size(n):
    for unit in ("o", "Ko", "Mo"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} Go"

def progress(remote):
    """(texte, fraction ou None, envois en attente)."""
    queue, stats = rc(remote, "vfs/queue"), rc(remote, "core/stats")
    waiting = {q["name"] for q in (queue or {}).get("queue", [])} | set(dirty(remote))
    if queue is None:
        return "État des envois indisponible pour le moment", None, True
    if not waiting:
        return "Tous les fichiers sont envoyés ✔", 1.0, False
    active = [t for t in (stats or {}).get("transferring", []) if t.get("name") in waiting]
    if not active:
        retry = any(q.get("tries", 0) > 1 for q in queue.get("queue", []))
        note = " (échec, nouvel essai prévu : voir le journal)" if retry else ""
        return f"{len(waiting)} fichier(s) en attente d’envoi{note}", 0.0, True
    total = sum(t.get("size", 0) for t in active)
    sent = sum(t.get("bytes", 0) for t in active)
    speed = sum(t.get("speed", 0) for t in active)
    fraction = min(sent / total, 1.0) if total > 0 else 0.0
    text = f"{active[0]['name']} : {fraction:.0%} · {size(speed)}/s"
    if speed > 0:
        left = int((total - sent) / speed)
        text += f" · reste {left // 60} min {left % 60:02d} s"
    if len(waiting) > 1:
        text += f" · {len(waiting)} fichiers en attente"
    return text, fraction, True

def downloads(remote):
    """[(texte, fraction)] des fichiers en cours de téléchargement."""
    queue, stats = rc(remote, "vfs/queue"), rc(remote, "core/stats")
    if queue is None:
        return []
    sending = {q["name"] for q in queue.get("queue", [])} | set(dirty(remote))
    lines = []
    for t in (stats or {}).get("transferring", []):
        total, done, speed = t.get("size", 0), t.get("bytes", 0), t.get("speed", 0)
        if t.get("name") in sending or "name" not in t:
            continue
        fraction = min(done / total, 1.0) if total > 0 else 0.0
        text = f"↓ {t['name']} : {fraction:.0%} · {size(speed)}/s"
        if speed > 0 and total > done:
            left = int((total - done) / speed)
            text += f" · reste {left // 60} min {left % 60:02d} s"
        lines.append((text, fraction))
    return lines

AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart/drive-sync.desktop"

def syncroot(folder):
    return folder + "-sync"

def syncing_lines(remote):
    """[(texte, fraction)] de la synchronisation de dossiers en cours."""
    stats = rc(remote + "-sync", "core/stats") or {}
    lines = []
    for t in stats.get("transferring", []):
        total, done, speed = t.get("size", 0), t.get("bytes", 0), t.get("speed", 0)
        fraction = min(done / total, 1.0) if total > 0 else 0.0
        lines.append((f"⇅ {t.get('name', '')} : {fraction:.0%} · {size(speed)}/s", fraction))
    return lines or [("⇅ Synchronisation en cours…", None)]

def covering(path, dirs):
    """Le dossier coché qui contient déjà path, sinon None."""
    return next((d for d in dirs if path.startswith(d + "/")), None)

def set_autostart(on):
    if not on:
        return AUTOSTART.unlink(missing_ok=True)
    AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
    AUTOSTART.write_text("[Desktop Entry]\nType=Application\nName=Drive Sync\n"
                         "Exec=drive-sync --background\nIcon=drive-sync\n")

def new_state():
    return {"busy": False, "connected": False, "mount": None, "text": "Déconnecté",
            "syncing": False, "proc": None, "cancel": False, "last": 0, "synctext": ""}

def remotes():
    r = subprocess.run([str(RCLONE), "listremotes"], capture_output=True, text=True)
    return r.stdout.split()

def backup():
    return CFG.with_name(CFG.name + ".bak")

def write_private(path, text):
    """Écrit à côté puis remplace : une coupure ne tronque jamais le fichier."""
    tmp = path.with_name(path.name + ".tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def read_json(path):
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None

def rclone_conf():
    r = subprocess.run([str(RCLONE), "config", "file"], capture_output=True, text=True, timeout=30)
    return Path(r.stdout.strip().splitlines()[-1])

def edit_conf(change):
    path = rclone_conf()
    conf = configparser.ConfigParser(interpolation=None)
    conf.optionxform = str
    if path.exists():
        conf.read(path)
    result = change(conf)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = io.StringIO()
    conf.write(out)
    write_private(path, out.getvalue())
    return result

def set_remote(remote, values):
    """Écrit le compte dans rclone.conf ; renvoie l'ancienne version (ou None)."""
    def change(conf):
        old = dict(conf[remote]) if conf.has_section(remote) else None
        conf[remote] = {**(old or {}), **values}
        return old
    return edit_conf(change)

def restore_remote(remote, old):
    def change(conf):
        conf.remove_section(remote)
        if old is not None:
            conf[remote] = old
    edit_conf(change)

def load():
    cfg = read_json(CFG)
    if cfg is None:
        if CFG.exists():  # abîmé : on le garde pour examen
            os.replace(CFG, CFG.with_name(CFG.name + ".corrompu"))
        cfg = read_json(backup()) or {}
    if "accounts" not in cfg:  # reprise du compte unique des versions précédentes
        accounts = []
        if f"{REMOTE}:" in remotes():
            accounts.append({"name": "Compte 1", "remote": REMOTE,
                             "folder": cfg.get("folder", str(Path.home() / "GoogleDrive")),
                             "done": cfg.get("done", [])})
        LOG.unlink(missing_ok=True)  # l'ancien journal pouvait contenir le jeton d'accès
        cfg = {"minutes": cfg.get("minutes", 5), "accounts": accounts}
    return cfg

def online(folder):
    return folder + "-en-ligne"

INDEXER = "org.freedesktop.Tracker3.Miner.Files"
PATTERN = "*-en-ligne"  # couvre tous les comptes, quel que soit leur nom

def index_exclusion(on):
    """Empêche (ou autorise) l'indexeur GNOME de lire les fichiers en ligne."""
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup(INDEXER, True) if source else None
    if not schema or not schema.has_key("ignored-directories"):
        return  # pas d'indexeur GNOME sur ce PC
    settings = Gio.Settings.new(INDEXER)
    dirs = settings.get_strv("ignored-directories")
    if (PATTERN in dirs) == on:
        return
    settings.set_strv("ignored-directories",
                      dirs + [PATTERN] if on else [d for d in dirs if d != PATTERN])
    Gio.Settings.sync()
    try:  # relancé seulement s'il tourne, pour qu'il lâche les fichiers
        subprocess.run(["systemctl", "--user", "try-restart", "localsearch-3.service",
                        "tracker-miner-fs-3.service"], capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        pass

def overlap(a, b):
    a, b = os.path.realpath(a), os.path.realpath(b)
    return os.path.commonpath([a, b]) in (a, b)

ASSISTANT = Path("/usr/lib/drive-sync/assistant-id-google.html")

def deb_field(path, field):
    try:
        r = subprocess.run(["dpkg-deb", "-f", str(path), field], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""

def installed_version():
    r = subprocess.run(["dpkg-query", "-W", "-f=${Version}", "drive-sync"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""

def newest_package(folder, current):
    """(version, chemin) du paquet drive-sync le plus récent que current, sinon None."""
    best = None
    for path in Path(folder).glob("*.deb"):
        if deb_field(path, "Package") != "drive-sync":
            continue
        found = deb_field(path, "Version")
        if found and number(found) > number(best[0] if best else current):
            best = (found, path)
    return best

REPO = "Philippe-LEV/Drive-sync"

def open_url(url):
    request = urllib.request.Request(url, headers={"User-Agent": "drive-sync"})
    return urllib.request.urlopen(request, timeout=20)

def parse_release(release, current):
    """(version, asset) du paquet publié s'il est plus récent que current, sinon None."""
    version = release.get("tag_name", "")
    if not re.fullmatch(r"\d+(\.\d+)+", version) or not number(version) > number(current):
        return None
    name = f"drive-sync_{version}_amd64.deb"
    prefix = f"https://github.com/{REPO}/releases/download/"
    for asset in release.get("assets", []):
        if asset.get("name") == name and asset.get("browser_download_url", "").startswith(prefix):
            return version, asset
    raise ValueError(f"La release {version} ne contient pas le fichier {name}.")

def latest_release(current):
    with open_url(f"https://api.github.com/repos/{REPO}/releases/latest") as r:
        return parse_release(json.load(r), current)

def download_package(version, asset, folder, progress=lambda fraction: None):
    """Télécharge puis vérifie le paquet ; lève une erreur au moindre écart."""
    Path(folder).mkdir(parents=True, exist_ok=True)
    target = Path(folder) / asset["name"]
    part = Path(f"{target}.part")
    digest = hashlib.sha256()
    try:
        with open_url(asset["browser_download_url"]) as r, part.open("wb") as out:
            while chunk := r.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
                if asset.get("size"):
                    progress(min(out.tell() / asset["size"], 1))
        expected = asset.get("digest") or ""
        if expected and expected != "sha256:" + digest.hexdigest():
            raise ValueError("Empreinte SHA-256 incorrecte.")
        if deb_field(part, "Package") != "drive-sync" or deb_field(part, "Version") != version:
            raise ValueError("Le fichier téléchargé n’est pas le paquet attendu.")
        try:
            with open_url(asset["browser_download_url"] + ".sig") as r:
                Path(f"{target}.sig").write_bytes(r.read(4096))
        except OSError:
            raise ValueError(f"Signature absente de la release : {asset['name']}.sig")
        if not signed(part, f"{target}.sig"):
            raise ValueError("Signature invalide : paquet refusé.")
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)
    return target

# Clé publique de l'auteur : seuls les paquets signés avec la clé privée correspondante sont installés
PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAyuxx9xuIVBee1z4/sMuH
QEUxu1OxlUccfrztrozog1J8N89msqxq0YMlY1rebUxfjSRXogSSWwBGIwkShnf2
t9/6Mbmy8GnjZlgOxJBOZqF0bTjsA1u5w3GyBVg+UX8C54bBrYvWe9RGaEBs0kqa
UfCbegCEVJixJyU4qwaL7QJjKKMdfFu+Vd0/Ywws6uQ6K2AqEjc/x565Ct5ZT5WT
jG+eayJRD62uXOGDTRSJwd0mxqZJXeKzt6pmR2agAT67AjBvvkLqBKdfXv12eYBj
ylTekoIaue/YrqXWWZhb+2ZY2nq1c9ob2sVIN2og83vFBLdRW0Xi/R2qVc3CwHBJ
0WRJISLyKkYwd6OnrnQo9fKOQBb9GIQSBN8OKH3vzoDfmBKZtnodm3x/CoxWYVY/
tx0rTQQNaHl8gP5lTtIj6VRFmHmO0L2Hz4YodsdINTFtLEuGDcENfhpPORhPuZ3W
OLMpH7I6VFMoDYXeI4ApZETtCJL9fWOZMwW0iNQYHyypAgMBAAE=
-----END PUBLIC KEY-----
"""

def signed(path, signature):
    with tempfile.NamedTemporaryFile("w", suffix=".pem") as key:
        key.write(PUBLIC_KEY)
        key.flush()
        return subprocess.run(["openssl", "dgst", "-sha256", "-verify", key.name, "-signature", str(signature),
                               str(path)], capture_output=True).returncode == 0

def install_signed(path, log, progress):
    """Vérifie une copie privée du paquet, puis installe cette même copie."""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / Path(path).name
        shutil.copy(path, copy)
        shutil.copy(f"{path}.sig", f"{copy}.sig")
        if not signed(copy, f"{copy}.sig"):
            raise ValueError("Signature invalide : paquet non installé.")
        return install_package(copy, log, progress)

def install_package(path, log, progress):
    """Installe avec apt-get et transmet l'avancement qu'il annonce (0 à 1)."""
    cmd = ["pkexec", "apt-get", "-o", "APT::Status-Fd=1", "install", "-y", str(Path(path).resolve())]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True, errors="replace")
    for line in proc.stdout:
        fields = line.split(":")
        if fields[0] == "pmstatus" and len(fields) > 2:
            try:
                progress(min(float(fields[2]) / 100, 1))
            except ValueError:
                pass
        else:
            log.write(line)
    return proc.wait() == 0

def user_dir(kind, fallback):
    try:
        found = subprocess.run(["xdg-user-dir", kind], capture_output=True, text=True).stdout.strip()
    except OSError:
        found = ""
    return Path(found) if found and Path(found) != Path.home() else Path.home() / fallback

def read_client(path):
    """Renvoie (ID, secret) d'un JSON « Application de bureau », sinon None."""
    try:
        d = json.loads(Path(path).read_text())["installed"]
        return d["client_id"], d["client_secret"]
    except (OSError, ValueError, KeyError, TypeError):
        return None

class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="local.drivesync")
        self.cfg, self.win = load(), None
        self.states = {a["remote"]: new_state() for a in self.cfg["accounts"]}
        self.labels, self.adding, self.updating, self.auth = {}, False, False, None
        self.save()

    def save(self):
        text = json.dumps(self.cfg, indent=2)
        write_private(CFG, text)
        write_private(backup(), text)

    def use_client(self, client):
        self.cid.set_text(client[0])
        self.secret.set_text(client[1])
        if self.confirm("Mémoriser cet ID client sur ce PC pour les prochains comptes ?"):
            self.cfg["client"] = list(client)
            self.save()
        self.say("ID client chargé. Page « Ajouter un compte » : donnez un nom puis ajoutez le compte.")

    def open_assistant(self):
        # copie dans Documents : un navigateur snap ne peut pas lire /usr/lib
        folder = user_dir("DOCUMENTS", "Documents")
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "Assistant Drive Sync.html"
        shutil.copy(ASSISTANT, target)
        self.open(target)

    def add_users(self):
        # Google n'a pas d'API pour cela : on ouvre la bonne page de la console
        self.say("Dans la page Google : choisissez le projet Drive Sync, puis « Utilisateurs tests », "
                 "« Add users », saisissez les adresses Gmail et enregistrez.")
        self.open("https://console.cloud.google.com/auth/audience")

    def find_json(self):
        folder = user_dir("DOWNLOAD", "Téléchargements")
        files = sorted(folder.glob("client_secret*.json"),
                       key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files:
            client = read_client(f)
            if client:
                if self.confirm(f"Importer « {f.name} » ?"):
                    self.use_client(client)
                return
        # rien trouvé : ouvrir le choix manuel
        self.say("Aucun fichier client_secret valide dans Téléchargements : choisissez-le.")
        self.import_json()

    def do_activate(self):
        if self.win:
            return self.win.show_all()
        self.hold()
        self.win = Gtk.ApplicationWindow(application=self, title="Drive Sync")
        self.win.set_default_size(700, 640)
        self.win.set_icon_name("drive-sync")
        self.win.connect("delete-event", lambda w, e: w.hide() or True)
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=8)
        self.win.add(main)
        self.status = Gtk.Label(label="Prêt", wrap=True, xalign=0)
        main.add(self.status)
        self.bar = Gtk.ProgressBar(show_text=True, no_show_all=True)
        main.add(self.bar)
        self.tabs = Gtk.Notebook(tab_pos=Gtk.PositionType.LEFT)
        main.pack_start(self.tabs, True, True, 0)
        def page(title):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=12)
            scroll = Gtk.ScrolledWindow()
            scroll.add(box)
            # un espace sépare les comptes des réglages
            self.tabs.append_page(scroll, Gtk.Label(label=title, xalign=0,
                                  margin_top=24 if title == "Ajouter un compte" else 4, margin_bottom=4))
            return scroll, box
        def heading(box, text):
            label = Gtk.Label(xalign=0, margin_top=6)
            label.set_markup(f"<b>{text}</b>")
            box.add(label)
        self.adding_page, box = page("Ajouter un compte")
        box.add(Gtk.Label(label=f"{MAX} comptes au maximum", xalign=0))
        heading(box, "Nommer et ajouter le compte")
        self.name = Gtk.Entry(placeholder_text="Nom du compte (ex. Travail)")
        box.add(self.name)
        self.button(box, "Ajouter ce compte Google", lambda *_: self.add_account())

        self.client_page, box = page("Créer l’ID client Google")
        heading(box, "1. Créer l’ID client Google (une seule fois)")
        self.button(box, "Créer mon ID client", lambda *_: self.open_assistant())
        self.button(box, "Ajouter des utilisateurs à l’ID client", lambda *_: self.add_users())
        heading(box, "2. Importer le fichier JSON")
        self.button(box, "Importer depuis Téléchargements", lambda *_: self.find_json())
        self.button(box, "Choisir un autre fichier JSON", self.import_json)
        self.cid = Gtk.Entry(placeholder_text="ID client Google")
        self.secret = Gtk.Entry(placeholder_text="Secret client", visibility=False)
        for w in (self.cid, self.secret):
            box.add(w)
        if self.cfg.get("client"):
            self.cid.set_text(self.cfg["client"][0])
            self.secret.set_text(self.cfg["client"][1])
        _, box = page("Configuration")
        heading(box, "Démarrage")
        start = Gtk.CheckButton(label="Lancer Drive Sync à l’ouverture de session")
        start.set_active(AUTOSTART.exists())
        start.connect("toggled", lambda w: set_autostart(w.get_active()))
        box.add(start)
        heading(box, "Transferts")
        note = Gtk.CheckButton(label="Notifier la fin des transferts")
        note.set_active(self.cfg.get("notify", True))
        note.connect("toggled", lambda w: (self.cfg.update(notify=w.get_active()), self.save()))
        box.add(note)
        row = Gtk.Box(spacing=8)
        row.add(Gtk.Label(label="Synchroniser toutes les (minutes)"))
        minutes = Gtk.SpinButton.new_with_range(1, 1440, 1)
        minutes.set_value(self.cfg.get("minutes", 5))
        minutes.connect("value-changed", lambda w: (self.cfg.update(minutes=w.get_value_as_int()), self.save()))
        row.add(minutes)
        box.add(row)
        heading(box, "Entretien")
        self.button(box, "Rechercher une mise à jour sur GitHub", lambda *_: self.check_github(manual=True))
        auto = Gtk.CheckButton(label="Rechercher les mises à jour au lancement")
        auto.set_active(self.cfg.get("check_updates", True))
        auto.connect("toggled", lambda w: (self.cfg.update(check_updates=w.get_active()), self.save()))
        box.add(auto)
        self.button(box, "Mettre à jour Drive Sync (dossier Téléchargements)",
                    lambda *_: self.update_app())
        self.button(box, "Vérifier et mettre à jour rclone", lambda *_: self.update_rclone())
        self.button(box, "Voir le journal", lambda *_: self.open(LOG))
        self.button(box, "Désinstaller Drive Sync", lambda *_: self.uninstall())
        self.button(box, "À propos", lambda *_: self.about())
        self.transfers, self.details, self.transferred = {}, [], False
        self.checking = False
        self.ind = Indicator.Indicator.new("drive-sync", "drive-sync",
                                           Indicator.IndicatorCategory.APPLICATION_STATUS)
        self.ind.set_status(Indicator.IndicatorStatus.ACTIVE)
        self.refresh()
        GLib.timeout_add_seconds(1, self.poll)
        GLib.timeout_add_seconds(1, lambda: self.update_states() or True)
        # sans compte ni ID client mémorisé, on commence par le créer
        first = not self.cfg["accounts"] and not self.cfg.get("client")
        self.tabs.set_current_page(self.tabs.page_num(self.client_page) if first else 0)
        if "--background" in sys.argv:
            main.show_all()
        else:
            self.win.show_all()
        reconnect = self.cfg.pop("reconnect", [])  # comptes connectés avant la mise à jour
        if reconnect:
            self.save()
        for acc in self.cfg["accounts"]:
            if acc.get("autoconnect") or acc["remote"] in reconnect:
                self.connect_drive(acc)
        if self.cfg.get("check_updates", True):
            self.check_github()

    def button(self, box, label, action):
        b = Gtk.Button(label=label)
        b.connect("clicked", action)
        box.add(b)
        return b

    def refresh(self):
        """Reconstruit la liste des comptes et le menu de l'icône."""
        while self.tabs.get_n_pages() > 3:
            self.tabs.remove_page(0)
        self.labels, self.bars, self.synclabels = {}, {}, {}
        menu = Gtk.Menu()
        def item(label, fn, to=menu):
            i = Gtk.MenuItem(label=label)
            i.connect("activate", fn)
            to.append(i)
        self.details, self.entries = [], {}
        for _ in range(5):
            line = Gtk.MenuItem(label="", sensitive=False, no_show_all=True)
            menu.append(line)
            self.details.append(line)
        item("Ouvrir Drive Sync", lambda *_: self.win.show_all())
        for acc in self.cfg["accounts"]:
            page = Gtk.ScrolledWindow()
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=12)
            page.add(inner)
            label = Gtk.Label(label=self.states[acc["remote"]]["text"], wrap=True, xalign=0)
            self.labels[acc["remote"]] = label
            inner.add(label)
            inner.add(Gtk.Label(label=online(acc["folder"]), wrap=True, xalign=0))
            bar = Gtk.ProgressBar(show_text=False, no_show_all=True)
            info = Gtk.Label(wrap=True, xalign=0, no_show_all=True)
            inner.add(info)
            inner.add(bar)
            def action(text, fn):
                return self.button(inner, text, lambda *_, f=fn, a=acc: f(a))
            action("Connexion", self.connect_drive)
            action("Déconnexion", self.disconnect_later)
            action("Ouvrir mes fichiers", self.open_online)
            force = action("Forcer la déconnexion", self.force_disconnect)
            force.set_sensitive(False)
            self.bars[acc["remote"]] = (info, bar, force)
            auto = Gtk.CheckButton(label="Connecter ce compte au démarrage de Drive Sync")
            auto.set_active(acc.get("autoconnect", False))
            auto.connect("toggled", lambda w, a=acc: (a.update(autoconnect=w.get_active()), self.save()))
            inner.add(auto)
            self.sync_widgets(inner, acc)
            inner.add(Gtk.Separator(margin_top=12))
            action("Renouveler l’autorisation Google", self.reauthorize)
            action("Retirer ce compte", self.remove_account)
            self.tabs.insert_page(page, Gtk.Label(label=acc["name"], xalign=0, ellipsize=3, width_chars=18, max_width_chars=18,
                                  tooltip_text=acc["name"], margin_top=4, margin_bottom=4), self.tabs.get_n_pages() - 3)
            page.show_all()
            sub = Gtk.Menu()
            item("Connexion", lambda *_, a=acc: self.connect_drive(a), sub)
            item("Déconnexion", lambda *_, a=acc: self.disconnect_later(a), sub)
            parent = Gtk.MenuItem(label=acc["name"])
            parent.set_submenu(sub)
            self.entries[acc["remote"]] = parent
            menu.append(parent)
        item("Quitter", lambda *_: self.stop())
        menu.show_all()
        self.menu = menu
        self.ind.set_menu(menu)
        self.update_indicator()

    def say(self, text, acc=None):
        def show():
            if acc is None:
                self.status.set_text(text)
            elif acc["remote"] in self.states:
                self.states[acc["remote"]]["text"] = text
                if acc["remote"] in self.labels:
                    self.labels[acc["remote"]].set_text(text)
        GLib.idle_add(show)

    def open(self, path):
        private_log()
        subprocess.Popen(["xdg-open", str(path)])

    def confirm(self, text):
        d = Gtk.MessageDialog(transient_for=self.win, modal=True, text=text,
                              message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.OK_CANCEL)
        answer = d.run()
        d.destroy()
        return answer == Gtk.ResponseType.OK

    def background(self, args, done, timeout=None, quiet=False):
        def work():
            try:
                with LOG.open("a") as log:
                    code = subprocess.run([str(RCLONE), *args], stderr=log, timeout=timeout,
                                          stdout=subprocess.DEVNULL if quiet else log).returncode
            except (OSError, subprocess.TimeoutExpired):
                code = 1
            def end():
                done(code == 0)
            GLib.idle_add(end)
        threading.Thread(target=work, daemon=True).start()

    def import_json(self, *_):
        d = Gtk.FileChooserDialog(title="Fichier JSON de Google", parent=self.win,
                                  action=Gtk.FileChooserAction.OPEN)
        d.add_buttons("Annuler", Gtk.ResponseType.CANCEL, "Importer", Gtk.ResponseType.OK)
        d.set_current_folder(str(user_dir("DOWNLOAD", "Téléchargements")))
        path = d.get_filename() if d.run() == Gtk.ResponseType.OK else None
        d.destroy()
        if path:
            client = read_client(path)
            if client:
                self.use_client(client)
            else:
                self.say("Choisissez le JSON d’un client « Application de bureau ».")

    def authorize(self, remote, done):
        cid, secret = self.cid.get_text().strip(), self.secret.get_text().strip()
        if not cid or not secret:
            return self.say("Importez d’abord le fichier JSON de Google (page « Créer l’ID client Google », étape 2).")
        if self.adding or self.updating:
            return self.say("Une autorisation ou une mise à jour est déjà en cours.")
        self.adding = True
        self.say("Autorisez l’accès dans le navigateur (5 minutes au maximum)…")
        try:
            previous = set_remote(remote, {"type": "drive", "client_id": cid,
                                           "client_secret": secret, "scope": "drive"})
        except (OSError, configparser.Error):
            self.adding = False
            return self.say("Impossible d’écrire la configuration de rclone.")
        args = [str(RCLONE), "config", "reconnect", f"{remote}:", "--auto-confirm"]
        self.link, self.auth, window = None, None, []
        def end(ok, busy_port):
            self.adding, self.auth = False, None
            for w in window:
                w.destroy()
            if not ok:
                restore_remote(remote, previous)
            done(ok)
            if busy_port:
                self.say("Une ancienne autorisation est restée ouverte : redémarrez la session, puis réessayez.")
        def show(url):
            window.append(self.link_window(url))
        def work():
            busy_port, code = False, 1
            try:
                # stdout contient le jeton : jamais dans le journal
                self.auth = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.PIPE, text=True)
                timer = threading.Timer(300, self.auth.kill)
                timer.start()
                with LOG.open("a") as log:
                    for line in self.auth.stderr:
                        log.write(line)
                        log.flush()
                        busy_port = busy_port or "address already in use" in line
                        found = re.search(r"http://127\.0\.0\.1:\d+/auth\?state=\S+", line)
                        if found:
                            GLib.idle_add(show, found.group())
                code = self.auth.wait()
                timer.cancel()
            except OSError:
                pass
            GLib.idle_add(end, code == 0, busy_port)
        threading.Thread(target=work, daemon=True).start()

    def cancel_auth(self):
        if self.auth and self.auth.poll() is None:
            self.auth.terminate()

    def link_window(self, url):
        """Recours si le navigateur ne s’ouvre pas tout seul."""
        w = Gtk.Window(title="Autorisation Google", resizable=False, transient_for=self.win)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=12)
        w.add(box)
        box.add(Gtk.Label(label="Si le navigateur ne s’est pas ouvert, utilisez ces boutons.\n"
                                "Le lien fonctionne uniquement sur ce PC."))
        link = Gtk.Entry(text=url, editable=False)
        box.add(link)
        def copy(*_):
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(url, -1)
        self.button(box, "Ouvrir le navigateur", lambda *_: self.open(url))
        self.button(box, "Copier le lien", copy)
        self.button(box, "Annuler l’ajout", lambda *_: self.cancel_auth())
        w.connect("delete-event", lambda w, e: w.hide() or True)
        w.show_all()
        return w

    def free_folder(self, name):
        base = str(Path.home() / f"GoogleDrive-{name}")
        used = [a["folder"] for a in self.cfg["accounts"]]
        folder, n = base, 2
        # un dossier déjà rempli ne doit pas être envoyé sur un autre compte
        while any(overlap(folder, u) or overlap(folder, online(u)) for u in used) or (
                os.path.isdir(folder) and os.listdir(folder)):
            folder, n = f"{base}-{n}", n + 1
        return folder

    def add_account(self):
        accounts = self.cfg["accounts"]
        if len(accounts) >= MAX:
            return self.say(f"Limite de {MAX} comptes atteinte.")
        name = " ".join(self.name.get_text().replace("/", " ").split())[:30]
        if not name or name.lower() in [a["name"].lower() for a in accounts]:
            return self.say("Donnez un nom différent à ce compte.")
        used = [a["remote"] for a in accounts]
        remote = next(r for r in (REMOTE, *(f"{REMOTE}{i}" for i in range(2, MAX + 1)))
                      if r not in used)
        def done(ok):
            if not ok:
                subprocess.run([str(RCLONE), "config", "delete", remote], capture_output=True)
                return self.say("Échec de l’ajout du compte (voir le journal).")
            folder = self.free_folder(name)
            accounts.append({"name": name, "remote": remote, "folder": folder, "done": []})
            self.states[remote] = new_state()
            self.save()
            self.name.set_text("")
            self.refresh()
            self.say(f"Compte « {name} » ajouté. Cliquez sur sa « Connexion ».")
        self.authorize(remote, done)

    def reauthorize(self, acc):
        st = self.states[acc["remote"]]
        if not self.cid.get_text().strip() or not self.secret.get_text().strip():
            self.tabs.set_current_page(self.tabs.page_num(self.client_page))
            return self.say("Importez le fichier JSON de Google, puis revenez sur l’onglet du compte "
                            "et cliquez à nouveau sur « Renouveler ».")
        if st["connected"]:
            return self.say("Déconnectez d’abord ce compte.", acc)
        if not self.confirm("Autorisez bien le MÊME compte Google, sinon les fichiers "
                            "des deux comptes seraient mélangés. Continuer ?"):
            return
        self.authorize(acc["remote"], lambda ok: self.say(
            "Autorisation renouvelée." if ok else "Échec de l’autorisation (voir le journal).", acc))

    def remove_account(self, acc):
        st = self.states[acc["remote"]]
        if self.adding or self.updating:
            return self.say("Attendez la fin de l’opération en cours.", acc)
        if self.pending(acc):
            return self.say("Envoi en cours : attendez la fin avant de retirer ce compte.", acc)
        lost = len(dirty(acc["remote"]))
        warning = (f" ATTENTION : {lost} fichier(s) non envoyé(s) seront définitivement perdus."
                   if lost else " Aucun fichier de Drive n’est supprimé.")
        if not self.confirm(f"Retirer « {acc['name']} » de ce PC ?" + warning):
            return
        if not self.disconnect_drive(acc):
            return
        # sinon un futur compte réutilisant ce nom enverrait ces fichiers
        for part in ("vfs", "vfsMeta"):
            shutil.rmtree(CACHE / part / acc["remote"], ignore_errors=True)
        subprocess.run([str(RCLONE), "config", "delete", acc["remote"]], capture_output=True)
        self.cfg["accounts"].remove(acc)
        del self.states[acc["remote"]]
        self.save()
        self.refresh()

    def sync_widgets(self, box, acc):
        box.add(Gtk.Separator())
        on = Gtk.CheckButton(label="Synchroniser des dossiers sur ce PC")
        on.set_active(acc.get("sync", False))
        on.connect("toggled", self.toggle_sync, acc)
        box.add(on)
        chosen = "\n".join("• " + d for d in acc.get("dirs", [])) or "Aucun dossier choisi"
        box.add(Gtk.Label(label=f"{chosen}\nCopie locale : {syncroot(acc['folder'])}", wrap=True, xalign=0))
        self.button(box, "Choisir les dossiers", lambda *_: self.choose_dirs(acc))
        self.button(box, "Synchroniser maintenant", lambda *_: self.sync(acc, manual=True))
        self.button(box, "Ouvrir la copie locale", lambda *_: self.open_local(acc))
        st = self.states[acc["remote"]]
        last = f"Dernière synchronisation : {acc['lastsync']}" if acc.get("lastsync") else ""
        label = Gtk.Label(label=st["synctext"] or last, wrap=True, xalign=0)
        box.add(label)
        self.synclabels[acc["remote"]] = label

    def sync_say(self, acc, text):
        st = self.states.get(acc["remote"])
        if st:
            st["synctext"] = text
            if acc["remote"] in self.synclabels:
                self.synclabels[acc["remote"]].set_text(text)

    def open_local(self, acc):
        os.makedirs(syncroot(acc["folder"]), exist_ok=True)
        self.open(syncroot(acc["folder"]))

    def toggle_sync(self, widget, acc):
        on = widget.get_active()
        if on == acc.get("sync", False):
            return
        if self.states[acc["remote"]]["syncing"]:
            widget.set_active(not on)
            return self.say("Attendez la fin de la synchronisation.", acc)
        if on and not self.confirm("La synchronisation va dans les deux sens : supprimer un fichier "
                                   "sur le PC le supprime aussi sur Drive, et inversement. Activer ?"):
            return widget.set_active(False)
        acc["sync"] = on
        if not on:  # à la réactivation, on repart d'une copie propre
            acc["synced"], acc["started"], acc["flush"] = [], [], []
        self.states[acc["remote"]]["last"] = 0
        self.save()

    def list_dirs(self, acc, path):
        try:
            r = subprocess.run([str(RCLONE), "lsf", "--dirs-only", f"{acc['remote']}:{path}"],
                               capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return sorted(d.rstrip("/") for d in r.stdout.splitlines()) if r.returncode == 0 else None

    def later(self, job, done):
        """job() hors de l'interface, puis done(résultat) dans l'interface."""
        def work():
            result = job()
            GLib.idle_add(lambda: done(result) and False)
        threading.Thread(target=work, daemon=True).start()

    def choose_dirs(self, acc):
        if self.states[acc["remote"]]["syncing"]:
            return self.say("Attendez la fin de la synchronisation.", acc)
        self.say("Lecture des dossiers de Drive…", acc)
        self.later(lambda: self.list_dirs(acc, ""), lambda top: self.dirs_dialog(acc, top))

    def dirs_dialog(self, acc, top):
        if acc["remote"] not in self.states or self.states[acc["remote"]]["syncing"]:
            return
        if top is None:
            return self.say("Impossible de lire Drive (voir la connexion Internet).", acc)
        self.say("Choisissez les dossiers.", acc)
        chosen, loading, alive = set(acc.get("dirs", [])), set(), [True]
        store = Gtk.TreeStore(bool, str, str)  # coché, nom, chemin
        def fill(parent, path, names):
            for name in names:
                full = f"{path}/{name}" if path else name
                row = store.append(parent, [full in chosen, name, full])
                store.append(row, [False, "Chargement…", ""])
        fill(None, "", top)
        tree = Gtk.TreeView(model=store, headers_visible=False)
        toggle = Gtk.CellRendererToggle()
        def toggled(_, row):
            it = store.get_iter(row)
            path = store[it][2]
            if path:
                store[it][0] = not store[it][0]
                chosen.symmetric_difference_update({path})
        toggle.connect("toggled", toggled)
        tree.append_column(Gtk.TreeViewColumn("", toggle, active=0))
        tree.append_column(Gtk.TreeViewColumn("", Gtk.CellRendererText(), text=1))
        def expanded(_, it, __):
            child = store.iter_children(it)
            path = store[it][2]
            if not child or store[child][2] or path in loading:
                return
            loading.add(path)
            ref = Gtk.TreeRowReference.new(store, store.get_path(it))
            def loaded(names):
                loading.discard(path)
                if names is None or not alive[0] or not ref.valid():
                    return
                row = store.get_iter(ref.get_path())
                placeholder = store.iter_children(row)
                fill(row, path, names)
                store.remove(placeholder)
                tree.expand_row(ref.get_path(), False)
            self.later(lambda: self.list_dirs(acc, path), loaded)
        tree.connect("row-expanded", expanded)
        d = Gtk.Dialog(title="Dossiers à synchroniser", transient_for=self.win, modal=True)
        d.add_buttons("Annuler", Gtk.ResponseType.CANCEL, "Valider", Gtk.ResponseType.OK)
        d.set_default_size(420, 460)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.add(tree)
        d.get_content_area().add(scroll)
        d.show_all()
        ok = d.run() == Gtk.ResponseType.OK
        alive[0] = False
        d.destroy()
        if ok:
            self.set_dirs(acc, chosen)

    def set_dirs(self, acc, chosen):
        acc["dirs"] = sorted(d for d in chosen if not covering(d, chosen))
        # dossiers retirés mais liés à un nouveau : à envoyer avant de déplacer leur copie
        dropped = [d for d in acc.get("synced", []) if d not in acc["dirs"]]
        acc["flush"] = sorted(set(acc.get("flush", [])) | set(dropped))
        for key in ("synced", "started"):
            acc[key] = [d for d in acc.get(key, []) if d in acc["dirs"]]
        self.states[acc["remote"]]["last"] = 0
        self.save()
        page = self.tabs.get_current_page()
        self.refresh()
        self.tabs.set_current_page(page)

    def sync(self, acc, manual=False):
        st = self.states[acc["remote"]]
        if st["syncing"]:
            return
        if not acc.get("sync") or not acc.get("dirs") or not st["connected"]:
            if manual:
                self.say("Connectez le compte, activez la synchronisation et choisissez des dossiers.", acc)
            return
        st.update(syncing=True, cancel=False)
        self.sync_say(acc, "Synchronisation en cours…")
        root = Path(syncroot(acc["folder"]))
        dirs, synced, started = list(acc["dirs"]), list(acc.get("synced", [])), list(acc.get("started", []))

        def run(args, log):
            socket = sock(acc["remote"] + "-sync")
            Path(socket).unlink(missing_ok=True)
            st["proc"] = subprocess.Popen([str(RCLONE), *args, "--rc", "--rc-addr", "unix://" + socket],
                                          stdout=log, stderr=log)
            if st["cancel"]:
                st["proc"].terminate()
            return st["proc"].wait() == 0

        def mark(key, d):
            def add():
                if d not in acc.setdefault(key, []):
                    acc[key].append(d)
                    self.save()
            GLib.idle_add(add)

        def bisync(remote, local):
            return ["bisync", remote, str(local), "--drive-skip-gdocs", "--create-empty-src-dirs",
                    "--resilient", "--recover", "--max-lock", "2m", "--conflict-resolve", "newer", "-v"]

        def one(d, log):
            local, remote = root / d, f"{acc['remote']}:{d}"
            first = d not in synced
            for old_dir in list(acc.get("flush", [])):
                if not (old_dir == d or covering(old_dir, [d]) or covering(d, [old_dir])):
                    continue
                if (root / old_dir).is_dir():
                    args = bisync(f"{acc['remote']}:{old_dir}", root / old_dir)
                    if not run(args, log):
                        return f"modifications de « {old_dir} » non envoyées, rien n’a été déplacé"
                acc["flush"].remove(old_dir)
                GLib.idle_add(self.save)
            if first:
                if self.list_dirs(acc, d) is None:
                    return "introuvable sur Drive"
                if d not in started and local.is_dir() and any(local.iterdir()):
                    # une ancienne copie pourrait renvoyer sur Drive des fichiers supprimés
                    stamp = time.strftime("%Y%m%d-%H%M%S")
                    old, n = Path(f"{root}-anciens") / stamp / d, 2
                    while old.exists():
                        old, n = Path(f"{root}-anciens") / f"{stamp}-{n}" / d, n + 1
                    old.parent.mkdir(parents=True, exist_ok=True)
                    local.rename(old)
                local.mkdir(parents=True, exist_ok=True)
                mark("started", d)
            elif not local.is_dir():
                def forget():
                    for key in ("synced", "started"):
                        if d in acc.get(key, []):
                            acc[key].remove(d)
                    self.save()
                GLib.idle_add(forget)
                return "copie locale introuvable, elle sera retéléchargée au prochain passage"
            args = bisync(remote, local)
            if first:
                args += ["--resync", "--resync-mode", "newer"]
            if not run(args, log):
                return "erreur (voir le journal)"
            mark("synced", d)

        def work():
            errors = []
            try:
                with LOG.open("a") as log:
                    for d in dirs:
                        if st["cancel"]:
                            break
                        problem = one(d, log)
                        if problem:
                            errors.append(f"{d} : {problem}")
            except OSError as e:
                errors.append(str(e))
            def end():
                st.update(syncing=False, proc=None, last=time.time())
                if st["cancel"]:
                    return self.sync_say(acc, "Synchronisation interrompue.")
                if errors:
                    return self.sync_say(acc, "Synchronisation incomplète.\n" + "\n".join(errors))
                acc["lastsync"] = time.strftime("%d/%m/%Y à %H:%M")
                self.save()
                self.sync_say(acc, f"Dernière synchronisation : {acc['lastsync']}")
            GLib.idle_add(end)
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        for acc in self.cfg["accounts"]:
            remote = acc["remote"]
            st = self.states[remote]
            if not st["connected"]:
                continue
            if time.time() - st["last"] >= self.cfg.get("minutes", 5) * 60:
                self.sync(acc)
            if not st["ready"] and st["mount"].poll() is None and os.path.ismount(online(acc["folder"])):
                st["ready"] = True
                self.say("Connecté : fichiers à la demande", acc)
            if st["busy"]:
                continue
            if st["mount"].poll() is not None:
                st["connected"] = False
                self.stop_sync(st)
                self.say("Échec : fichiers en ligne indisponibles (voir le journal).", acc)
                self.show_progress(remote, "", None, False)
                continue
            st["busy"] = True  # une seule interrogation à la fois
            def work(r=remote, state=st):
                result, down = progress(r), downloads(r)
                if state["syncing"]:
                    down = down + syncing_lines(r)
                def end():
                    state["busy"] = False
                    if state["connected"]:
                        self.show_progress(r, *result)
                        text, fraction, pending = result
                        up = [("↑ " + text, fraction)] if pending and fraction is not None else []
                        if pending and fraction is None:  # montage illisible : on garde ses lignes
                            up = [l for l in self.transfers.get(r, []) if l[0][0] in "↑↓" and l not in down]
                        self.transfers[r] = up + down
                        self.update_indicator()
                GLib.idle_add(end)
            threading.Thread(target=work, daemon=True).start()
        self.update_indicator()
        return True

    def update_states(self):
        """État de chaque compte dans le menu de l'icône."""
        for acc in self.cfg["accounts"]:
            st, entry = self.states[acc["remote"]], self.entries.get(acc["remote"])
            if not entry:
                continue
            mount = st.get("mount")
            if not st["connected"]:
                state = "⚪ {} : déconnecté"
            elif st.get("ready") and mount and mount.poll() is None:
                state = "🟢 {} : connecté"
            else:
                state = "🟡 {} : connexion en cours"
            text = state.format(acc["name"])
            if entry.get_label() != text:
                entry.set_label(text)

    def update_indicator(self):
        self.update_states()
        names = {a["remote"]: a["name"] for a in self.cfg["accounts"]}
        lines = [(f"{names.get(remote, remote)} — {text}", fraction)
                 for remote, found in self.transfers.items() for text, fraction in found]
        done = [fraction for _, fraction in lines if fraction is not None]
        label = f"{sum(done) / len(done):.0%}" if done else ("…" if lines else "")
        self.ind.set_label(label, "100%")
        for i, widget in enumerate(self.details):
            if i < len(lines):
                widget.set_label(lines[i][0])
            widget.set_visible(i < len(lines))
        if done:
            self.transferred = True
        elif not lines and self.transferred:
            self.transferred = False
            failed = any(s["synctext"].startswith("Synchronisation incomplète") for s in self.states.values())
            if self.cfg.get("notify", True):
                self.notify("Des erreurs sont survenues : voir Drive Sync." if failed
                            else "Transferts terminés.")

    def notify(self, text):
        try:
            Gio.bus_get_sync(Gio.BusType.SESSION, None).call(
                "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications", "Notify",
                GLib.Variant("(susssasa{sv}i)", ("Drive Sync", 0, "drive-sync", "Drive Sync", text, [], {}, -1)),
                None, Gio.DBusCallFlags.NONE, -1, None, None)
        except GLib.Error:
            pass  # pas de service de notification

    def show_progress(self, remote, text, fraction, pending):
        if not text:  # compte déconnecté
            self.transfers.pop(remote, None)
            if not any(self.transfers.values()):
                self.transferred = False  # interrompu, pas terminé
            self.update_indicator()
        if remote not in self.bars:
            return
        info, bar, force = self.bars[remote]
        info.set_text(text)
        info.set_visible(bool(text))
        bar.set_visible(pending and fraction is not None)
        bar.set_fraction(fraction or 0)
        state = self.states.get(remote)
        force.set_sensitive(pending or bool(state and state["syncing"]))

    def connect_drive(self, acc):
        st = self.states[acc["remote"]]
        if st["connected"] or st.get("closing"):
            return
        if self.updating:
            return self.say("Attendez la fin de l’opération en cours.", acc)
        if f"{acc['remote']}:" not in remotes():
            return self.say("Autorisation absente : renouvelez-la.", acc)
        point = online(acc["folder"])
        try:
            subprocess.run(["fusermount3", "-uz", point], capture_output=True)
            os.makedirs(point, exist_ok=True)
            index_exclusion(True)  # avant le montage
            Path(sock(acc["remote"])).unlink(missing_ok=True)
            with LOG.open("a") as log:
                st["mount"] = subprocess.Popen(
                    [str(RCLONE), "mount", f"{acc['remote']}:", point,
                     "--vfs-cache-mode", "full", "--vfs-cache-max-size", "2G",
                     "--vfs-cache-max-age", "1h",
                     "--poll-interval", "30s", "--rc",
                     "--rc-addr", "unix://" + sock(acc["remote"])], stdout=log, stderr=log)
        except OSError:
            return self.say("Échec de la connexion (voir le journal).", acc)
        st["connected"], st["last"], st["ready"] = True, 0, False
        self.say("Connexion en cours…", acc)

    def stop_sync(self, st):
        st["cancel"] = True
        proc = st["proc"]
        if proc and proc.poll() is None:
            proc.terminate()

    def pending(self, acc):
        st = self.states[acc["remote"]]
        if st["syncing"]:
            return True
        if not st["connected"] or not st.get("ready") or st["mount"].poll() is not None:
            return False
        return progress(acc["remote"])[2]

    def force_disconnect(self, acc):
        if self.confirm("Un envoi ou une synchronisation n’est pas terminé : Drive n’est pas à jour. "
                        "Les fichiers restent sur ce PC et seront repris à la prochaine "
                        "connexion de ce compte. Forcer la déconnexion ?"):
            self.disconnect_later(acc, force=True)

    def disconnect_later(self, acc, force=False):
        st = self.states[acc["remote"]]
        if not st["connected"] or st.get("closing"):
            return
        st["closing"] = True
        self.say("Déconnexion…", acc)
        def checked(pending):
            if pending or (not force and st["syncing"]):
                st["closing"] = False
                return self.say("Envoi ou synchronisation en cours : déconnexion bloquée.", acc)
            st["connected"] = False
            self.stop_sync(st)
            mount, point = st["mount"], online(acc["folder"])
            def close():
                if mount and mount.poll() is None:
                    mount.terminate()
                    try:
                        mount.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        mount.kill()
                    subprocess.run(["fusermount3", "-uz", point], capture_output=True)
            def closed(_):
                st.update(closing=False, mount=None)
                self.show_progress(acc["remote"], "", None, False)
                self.say("Déconnecté : des fichiers restent à envoyer, reconnectez ce compte."
                         if dirty(acc["remote"]) else "Déconnecté", acc)
            self.later(close, closed)
        self.later(lambda: not force and self.pending(acc), checked)

    def disconnect_drive(self, acc, force=False):
        st = self.states[acc["remote"]]
        if not force and self.pending(acc):
            self.win.show_all()
            self.tabs.set_current_page(self.cfg["accounts"].index(acc))
            self.say("Envoi ou synchronisation en cours : déconnexion bloquée.", acc)
            return False
        st["connected"] = False
        self.stop_sync(st)
        mount = st["mount"]
        if mount and mount.poll() is None:
            mount.terminate()
            try:
                mount.wait(timeout=10)
            except subprocess.TimeoutExpired:
                mount.kill()
            subprocess.run(["fusermount3", "-uz", online(acc["folder"])], capture_output=True)
        st["mount"] = None
        self.show_progress(acc["remote"], "", None, False)
        self.say("Déconnecté : des fichiers restent à envoyer, reconnectez ce compte."
                 if dirty(acc["remote"]) else "Déconnecté", acc)
        return True

    def open_online(self, acc):
        mount = self.states[acc["remote"]]["mount"]
        if mount and mount.poll() is None and self.states[acc["remote"]]["ready"]:
            self.open(online(acc["folder"]))
        else:
            self.say("Connexion en cours…" if mount else "Cliquez d’abord sur « Connexion ».", acc)

    def working(self):
        return self.adding or self.updating or any(s["connected"] for s in self.states.values())

    def check_rclone(self):
        """Au lancement : propose la nouvelle version de rclone, sinon reste silencieux."""
        def search():
            try:
                r = subprocess.run([str(RCLONE), "selfupdate", "--check"],
                                   capture_output=True, text=True, timeout=60)
            except (OSError, subprocess.TimeoutExpired):
                return ""
            return newer_rclone(r.stdout, version(RCLONE))
        def found(new):
            if not new or self.adding or self.updating:
                return
            self.win.show_all()
            if self.confirm(f"rclone {new} est disponible. L’installer ?\n\n"
                            "Les comptes connectés seront déconnectés puis reconnectés."):
                self.apply_rclone()
        self.later(search, found)

    def apply_rclone(self):
        if self.adding or self.updating or any(self.pending(a) for a in self.cfg["accounts"]):
            return self.say("Opération en cours : mise à jour de rclone reportée.")
        closed = []
        for acc in self.cfg["accounts"]:
            if self.states[acc["remote"]]["connected"]:
                if not self.disconnect_drive(acc):
                    break
                closed.append(acc)
        else:
            self.updating = True
            self.say("Mise à jour de rclone…")
            def install():
                before = version(RCLONE)
                try:
                    with LOG.open("a") as log:
                        code = subprocess.run([str(RCLONE), "selfupdate"], stdout=log,
                                              stderr=log, timeout=600).returncode
                except (OSError, subprocess.TimeoutExpired):
                    code = 1
                after = version(RCLONE)
                return after if code == 0 and after and after != before else ""
            def done(after):
                self.updating = False
                for acc in closed:
                    self.connect_drive(acc)
                text = (f"Mise à jour terminée : rclone {after} est installé." if after
                        else "Échec de la mise à jour de rclone (voir le journal).")
                self.say(text)
                self.inform(text)
            return self.later(install, done)
        for acc in closed:  # un compte a refusé la déconnexion
            self.connect_drive(acc)

    def update_rclone(self):
        if self.working() or any(s["connected"] for s in self.states.values()):
            return self.say("Déconnectez tous les comptes et attendez la fin des opérations avant la mise à jour.")
        self.updating = True
        self.say("Vérification de la version de rclone…")
        def work():
            before = version(RCLONE)
            try:
                with LOG.open("a") as log:
                    code = subprocess.run([str(RCLONE), "selfupdate"], stdout=log,
                                          stderr=log, timeout=600).returncode
            except (OSError, subprocess.TimeoutExpired):
                code = 1
            after = version(RCLONE)
            if code != 0 or not after:
                text = "Échec de la mise à jour (voir le journal)."
            elif after == before:
                text = f"La dernière version est déjà installée ({after})."
            else:
                text = f"rclone mis à jour vers la version {after}."
            def end():
                self.updating = False
                self.status.set_text(text)
            GLib.idle_add(end)
        threading.Thread(target=work, daemon=True).start()

    def about_dialog(self):
        d = Gtk.AboutDialog(transient_for=self.win, modal=True, program_name="Drive Sync",
                            version=installed_version(), logo_icon_name="drive-sync",
                            copyright="© 2026 Philippe LEVEQUE",
                            comments="Créé avec l’aide de Claude AI",
                            license_type=Gtk.License.MIT_X11)
        return d

    def about(self):
        d = self.about_dialog()
        d.run()
        d.destroy()

    def check_github(self, manual=False):
        current = installed_version()
        if self.checking or self.updating or not current:
            return
        self.checking = True
        if manual:
            self.say("Recherche d’une mise à jour sur GitHub…")
        def search():
            try:
                return latest_release(current), ""
            except (OSError, ValueError) as error:
                return None, str(error)
        def found(result):
            self.checking = False
            release, error = result
            if not release:  # au lancement, on reste silencieux
                if manual:
                    return self.say(f"Recherche impossible : {error}" if error else f"Drive Sync {current} est à jour.")
                return self.check_rclone()
            if self.adding or self.updating:
                return
            version, asset = release
            self.win.show_all()
            if not self.confirm(f"Drive Sync {version} est disponible (version actuelle : {current}).\n\n"
                                "La télécharger et l’installer ? Les comptes seront déconnectés "
                                "puis l’application redémarrera."):
                return None if manual else self.check_rclone()
            self.updating = True
            self.say("Téléchargement en cours…")
            def fetch():
                try:
                    return download_package(version, asset, user_dir("DOWNLOAD", "Téléchargements"),
                                            lambda f: self.show_bar("Téléchargement", f)), ""
                except (OSError, ValueError) as error:
                    return None, str(error)
            def fetched(result):
                self.updating = False
                path, error = result
                self.show_bar("", 0)
                if not path:
                    return self.say(f"Téléchargement échoué : {error}")
                self.install_update(version, path)
            self.later(fetch, fetched)
        self.later(search, found)

    def update_app(self):
        if self.adding or self.updating:
            return self.say("Attendez la fin de l’opération en cours avant la mise à jour.")
        current = installed_version()
        if not current:
            return self.say("Version installée introuvable.")
        found = newest_package(user_dir("DOWNLOAD", "Téléchargements"), current)
        if not found:
            return self.say(f"Aucune version plus récente que {current} dans Téléchargements.")
        new, path = found
        if not Path(f"{path}.sig").is_file():
            return self.say(f"Signature absente : placez {path.name}.sig à côté du paquet dans Téléchargements.")
        if not self.confirm(f"Installer Drive Sync {new} (version actuelle : {current}) ?\n\n{path.name}\n\n"
                            "Les comptes seront déconnectés puis Drive Sync redémarrera.\n"
                            "N’installez que le fichier que vous avez vous-même téléchargé d’une source sûre."):
            return
        self.install_update(new, path)

    def install_update(self, new, path):
        # on vérifie tous les comptes avant d'en déconnecter un seul
        if self.adding or self.updating or any(self.pending(a) for a in self.cfg["accounts"]):
            return self.say("Envoi, synchronisation ou autre opération en cours : mise à jour reportée.")
        connected = [a for a in self.cfg["accounts"] if self.states[a["remote"]]["connected"]]
        closed = []
        for acc in connected:
            if not self.disconnect_drive(acc):
                for other in closed:
                    self.connect_drive(other)
                return
            closed.append(acc)
        self.updating = True
        self.say("Installation en cours…")
        self.win.show_all()
        self.show_bar("Installation", 0)
        def install():
            try:
                with LOG.open("a") as log:
                    return install_signed(path, log, lambda f: self.show_bar("Installation", f))
            except (OSError, ValueError) as error:
                with LOG.open("a") as log:
                    log.write(f"{error}\n")
                return False
        def done(ok):
            self.updating = False
            self.show_bar("Installation" if ok else "", 1 if ok else 0)
            if not ok:
                for acc in closed:
                    self.connect_drive(acc)
                return self.say("Mise à jour annulée ou échouée (voir le journal).")
            self.cfg["reconnect"] = [a["remote"] for a in closed]
            self.save()
            self.win.show_all()
            self.inform(f"Mise à jour terminée : Drive Sync {new} est installé.\n\n"
                        "L’application va redémarrer.")
            self.restart()
        self.later(install, done)

    def show_bar(self, label, fraction):
        """Appelable depuis un fil de travail ; label vide pour masquer."""
        def draw():
            self.bar.set_visible(bool(label))
            self.bar.set_fraction(fraction)
            self.bar.set_text(f"{label} : {fraction:.0%}")
            return False
        GLib.idle_add(draw)

    def inform(self, text):
        d = Gtk.MessageDialog(transient_for=self.win, modal=True, message_type=Gtk.MessageType.INFO,
                              buttons=Gtk.ButtonsType.OK, text=text)
        d.run()
        d.destroy()

    def restart(self):
        # le délai laisse cette instance se fermer avant que la nouvelle démarre
        subprocess.Popen(["sh", "-c", "sleep 2; exec /usr/bin/drive-sync"], start_new_session=True)
        self.quit()

    def uninstall(self):
        accounts = list(self.cfg["accounts"])
        if self.adding or self.updating:
            return self.say("Attendez la fin de l’opération en cours.")
        # envois en attente, y compris ceux d'un compte déconnecté
        if any(self.pending(a) or dirty(a["remote"]) for a in accounts):
            return self.say("Désinstallation impossible : des fichiers restent à envoyer ou une "
                            "synchronisation est en cours. Connectez le compte et attendez la fin.")
        if not self.confirm("Désinstaller Drive Sync ?\n\nL’application, ses réglages, ses accès "
                            "Google sur ce PC et son cache seront supprimés. Vos dossiers "
                            "GoogleDrive et vos fichiers sur Drive sont conservés."):
            return
        for acc in accounts:
            if not self.disconnect_drive(acc):
                return
        self.updating = True  # bloque les autres actions
        self.win.set_sensitive(False)
        def work():
            try:
                code = subprocess.run(["pkexec", "/usr/bin/apt-get", "purge", "-y", "drive-sync"],
                                      capture_output=True).returncode
            except OSError:
                code = 1
            GLib.idle_add(end, code)
        def end(code):
            if code != 0:
                self.updating = False
                self.win.set_sensitive(True)
                return self.say("Désinstallation annulée ou refusée : rien n’a été supprimé.")
            self.cleanup(accounts)
            d = Gtk.MessageDialog(transient_for=self.win, modal=True,
                                  message_type=Gtk.MessageType.INFO, buttons=Gtk.ButtonsType.OK,
                                  text="Drive Sync est désinstallé. Vos fichiers sont conservés.")
            d.run()
            d.destroy()
            self.quit()
        threading.Thread(target=work, daemon=True).start()

    def cleanup(self, accounts):
        """Supprime les données de l'application, jamais les fichiers de l'utilisateur."""
        for acc in accounts:
            remote = acc["remote"]
            subprocess.run([str(RCLONE), "config", "delete", remote], capture_output=True)
            for part in ("vfs", "vfsMeta"):
                shutil.rmtree(CACHE / part / remote, ignore_errors=True)
            for f in (CACHE / "bisync").glob(f"{remote}_*"):
                f.unlink(missing_ok=True)
            Path(sock(remote)).unlink(missing_ok=True)
            try:
                os.rmdir(online(acc["folder"]))  # seulement s'il est vide
            except OSError:
                pass
        set_autostart(False)
        index_exclusion(False)
        (Path.home() / ".local/share/applications/drive-sync.desktop").unlink(missing_ok=True)
        (user_dir("DOCUMENTS", "Documents") / "Assistant Drive Sync.html").unlink(missing_ok=True)
        shutil.rmtree(RCLONE.parent, ignore_errors=True)
        shutil.rmtree(CONF, ignore_errors=True)

    def stop(self):
        if self.updating:
            return self.say("Attendez la fin de la mise à jour avant de quitter.")
        blocked = [a for a in self.cfg["accounts"] if self.pending(a)]
        if blocked:
            self.win.show_all()
            self.tabs.set_current_page(self.cfg["accounts"].index(blocked[0]))
            return self.say("Impossible de quitter : un envoi ou une synchronisation n’est pas terminé.")
        for acc in self.cfg["accounts"]:
            self.disconnect_drive(acc, force=True)
        if self.adding:
            self.cancel_auth()
        self.quit()

if __name__ == "__main__":
    GLib.set_prgname("drive-sync")
    prepare_rclone()
    if AUTOSTART.exists():
        set_autostart(True)
    app = App()
    private_log()
    def report(kind, value, trace):
        """Une erreur derrière un bouton ne doit pas rester invisible."""
        with LOG.open("a") as log:
            traceback.print_exception(kind, value, trace, file=log)
        if app.win:
            app.status.set_text(f"Erreur : {kind.__name__} : {value}")
    sys.excepthook = report
    app.run()
