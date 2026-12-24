"""Enforcement-ядро: единственная точка, через которую агенты выполняют команды на сервере.

Граница (см. README «Безопасность»):
  read      — диагностические команды; разрешены агентам всегда и везде;
  mutate    — всё, что меняет сервер или данные; выполняется ТОЛЬКО в фазе executing
              при одобренном плане (approved=True), после автоматического бэкапа;
  forbidden — самое разрушительное (rm -rf по системным путям, форматирование дисков,
              reboot, DROP DATABASE/TRUNCATE/DELETE без WHERE, правка sudoers, kill sshd
              и т.п.); не выполняется НИКОГДА, даже по одобренному плану.

Классификация — разбор команды (shlex + рекурсия по bash -c, $(...), пайпам,
редиректам, sudo), а не текст промпта: модель не может обойти guard, потому что
у неё нет другого канала на сервер, кроме инструмента run_command -> guard.execute.

Философия отказобезопасности: ошибка классификатора может быть излишне строгой
(команда уйдёт в mutate и потребует плана), но не излишне мягкой: всё, что не
распознано как чтение, считается мутацией; всё, что не распарсилось, — тоже.
"""
import re
import shlex
from dataclasses import dataclass, field

from .exec_result import ExecResult

READ = "read"
MUTATE = "mutate"
FORBIDDEN = "forbidden"

_MAX_DEPTH = 6


@dataclass
class Verdict:
    decision: str = READ
    reason: str = ""
    file_targets: list = field(default_factory=list)

    def merge(self, other: "Verdict"):
        """Худшее решение побеждает (forbidden > mutate > read)."""
        rank = {READ: 0, MUTATE: 1, FORBIDDEN: 2}
        if rank.get(other.decision, 2) > rank.get(self.decision, 0):
            self.decision = other.decision
            self.reason = other.reason
        elif other.decision == self.decision and other.reason and not self.reason:
            self.reason = other.reason
        for t in other.file_targets:
            if t not in self.file_targets:
                self.file_targets.append(t)


# Корневые каталоги: rm -rf / chmod -R по ним — forbidden.
CRITICAL_PATHS = {
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib32", "/lib64",
    "/media", "/mnt", "/opt", "/root", "/run", "/sbin", "/srv", "/sys", "/usr",
    "/var",
}

# Пути, запись в которые запрещена всегда (обход ограничений / бэкдор).
_PROTECTED_RE = [
    re.compile(r"^/etc/sudoers(\.d(/.*)?)?$"),
    re.compile(r"^/root/\.ssh(/.*)?$"),
    re.compile(r"\.ssh/authorized_keys$"),
]

DEV_OK = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"}

_REDIRECT_OPS = {">", ">>", "<", ">&", "&>", "1>", "2>", "2>>", "1>>", "&>>", "<>", "<&"}

_SUBST_RE = re.compile(r"\$\(([^()]*)\)")
_BACKTICK_RE = re.compile(r"`([^`]*)`")

# --- SQL ---
SQL_FORBIDDEN_RE = re.compile(
    r"\bdrop\s+(database|schema|table|type|domain|owned|role|user|group|language|extension)\b"
    r"|\btruncate(\s+table)?\b"
    r"|\balter\s+system\b",
    re.I,
)
SQL_MUTATING_RE = re.compile(
    r"\b(insert|update|delete|alter|create|drop|grant|revoke|comment|lock|vacuum|analyze|"
    r"reindex|cluster|copy|call|do|merge|refresh|import|listen|notify|unlisten|discard|"
    r"prepare|execute|setval|nextval|lo_import|lo_export|dblink|pg_terminate_backend|"
    r"pg_reload_conf|pg_rotate_logfile|security\s+label)\b"
    r"|\bfor\s+update\b",
    re.I,
)
SQL_READ_START_RE = re.compile(
    r"^\s*\(?\s*(select|explain|show|with|table|values|begin|commit|rollback|savepoint|"
    r"release|set|reset|checkpoint)\b",
    re.I,
)
PSQL_READ_META = {
    "\\l", "\\d", "\\dt", "\\dv", "\\di", "\\ds", "\\dn", "\\dp", "\\df", "\\z",
    "\\du", "\\dg", "\\conninfo", "\\encoding", "\\copyright", "\\q", "\\p", "\\g",
    "\\x", "\\c", "\\l+", "\\d+", "\\dt+", "\\dv+", "\\dm", "\\ds+", "\\dfa",
}

# --- бинарники, запрещённые целиком ---
FORBIDDEN_BINARIES = {
    "mkfs", "mkfs.ext2", "mkfs.ext3", "mkfs.ext4", "mkfs.xfs", "mkfs.btrfs",
    "mkfs.vfat", "mkfs.fat", "mkfs.ntfs", "wipefs", "shred", "shutdown", "reboot",
    "poweroff", "halt", "telinit", "fdisk", "sfdisk", "cfdisk", "parted", "mkbootusb",
    "hdparm", "tune2fs", "debugfs", "pvremove", "vgremove", "lvremove", "mdadm",
    "visudo", "vipw", "vigr",
}

# --- бинарники, безопасные для чтения в любой форме ---
READONLY_BINARIES = {
    "cat", "tac", "nl", "head", "tail", "wc", "sort", "uniq", "cut", "tr", "comm",
    "cmp", "diff", "zcat", "zgrep", "xxd", "od", "hexdump", "strings", "md5sum",
    "sha1sum", "sha256sum", "sha512sum", "cksum", "file", "stat", "du", "df", "free",
    "ps", "pgrep", "pidof", "uptime", "w", "who", "last", "lastlog", "vmstat",
    "iostat", "lscpu", "lsblk", "blkid", "lsattr", "getfacl", "getent", "ss",
    "netstat", "lsof", "which", "whereis", "type", "printenv", "locale", "id",
    "groups", "whoami", "logname", "tty", "basename", "dirname", "realpath",
    "readlink", "seq", "date", "sleep", "true", "false", "echo", "printf", "uname",
    "arch", "nproc", "lsmod", "lspci", "lsusb", "dmidecode", "sestatus",
    "getenforce", "systemd-detect-virt", "ls", "grep", "egrep", "fgrep", "rg",
    "apt-cache", "pg_dump", "pg_dumpall", "pg_isready", "pg_lsclusters",
    "pg_controldata", "ping", "dig", "nslookup", "host", "env", "test", "[",
}

SYSTEMCTL_READ = {
    "status", "is-active", "is-enabled", "is-failed", "is-system-running", "show",
    "cat", "list-units", "list-unit-files", "list-timers", "list-sockets",
    "list-dependencies", "help", "get-default", "show-environment", "--version",
}
SYSTEMCTL_FORBIDDEN = {
    "reboot", "poweroff", "halt", "suspend", "hibernate", "hybrid-sleep",
    "suspend-then-hibernate", "emergency", "rescue", "exit", "isolate", "kexec",
}

_AWK_WRITE_RE = re.compile(
    r"system\s*\(|\|&|>>|>\s*\"|>\"|\|\s*\"|\|\""
)


def _basename(cmd: str) -> str:
    return cmd.rsplit("/", 1)[-1] if "/" in cmd else cmd


def _tokens(text: str) -> list:
    lex = shlex.shlex(text, posix=True, punctuation_chars=";<>|&")
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


class Guard:
    """Классификатор и исполнитель команд. См. docstring модуля."""

    def __init__(self, backup=None, cmd_timeout: int = 60):
        self.backup = backup
        self.cmd_timeout = cmd_timeout

    # ------------------------------------------------------------------ #
    # Классификация
    # ------------------------------------------------------------------ #

    def classify(self, command: str, depth: int = 0) -> Verdict:
        command = (command or "").strip()
        if not command:
            return Verdict(READ, "пустая команда")
        if depth > _MAX_DEPTH:
            return Verdict(MUTATE, "слишком глубокая вложенность — не разбирается")

        # Подстановки команд $(...) и `...`: содержимое выполняется на сервере,
        # поэтому классифицируем его как самостоятельную команду.
        verdict = Verdict()
        cleaned = command
        for pattern in (_SUBST_RE, _BACKTICK_RE):
            while True:
                m = pattern.search(cleaned)
                if not m:
                    break
                verdict.merge(self.classify(m.group(1), depth + 1))
                cleaned = cleaned[: m.start()] + "_SUBST_" + cleaned[m.end():]

        try:
            tokens = _tokens(cleaned)
        except ValueError:
            return Verdict(MUTATE, "не удалось безопасно разобрать команду (кавычки)")

        verdict.merge(self._walk(tokens, depth))

        # Защищённые пути: ЛЮБАЯ мутация, задевающая sudoers/authorized_keys/root-ssh,
        # запрещена. Ищем по сырым словам команды — так ловятся и tee, и sed-скрипты,
        # и редиректы, и аргументы любых бинарников.
        if verdict.decision == MUTATE:
            words = re.findall(r"[^\s;|&]+", cleaned) + list(verdict.file_targets)
            for w in words:
                w = w.rstrip("/")
                if any(p.match(w) for p in _PROTECTED_RE):
                    return Verdict(
                        FORBIDDEN,
                        f"запись в защищённый путь {w} запрещена всегда (обход ограничений)",
                    )
        return verdict

    def _walk(self, tokens: list, depth: int) -> Verdict:
        """Разбор на сегменты по ; | && ||, редиректы внутри сегментов."""
        verdict = Verdict()
        segment = []
        segments = []

        def flush():
            if segment:
                segments.append(list(segment))
                segment.clear()

        i = 0
        while i < len(tokens):
            t = tokens[i]
            if t in (";", "|", "&&", "||"):
                flush()
            elif t in ("(", ")"):
                verdict.merge(Verdict(MUTATE, "подоболочка/функция — не разбирается"))
                flush()
            else:
                segment.append(t)
            i += 1
        flush()

        for seg in segments:
            verdict.merge(self._segment(seg, depth))
            if verdict.decision == FORBIDDEN:
                # Полный разбор дальше не нужен, но причины полезны — продолжим.
                break
        return verdict

    def _segment(self, tokens: list, depth: int) -> Verdict:
        verdict = Verdict()
        # Редиректы: оператор + следующий токен-цель.
        rest = []
        i = 0
        while i < len(tokens):
            t = tokens[i]
            if t in _REDIRECT_OPS:
                if i + 1 >= len(tokens) or tokens[i + 1] in _REDIRECT_OPS | {
                    ";", "|", "&&", "||",
                }:
                    verdict.merge(Verdict(MUTATE, "некорректный редирект"))
                    i += 1
                    continue
                target = tokens[i + 1]
                i += 2
                if t == "<":
                    # Чтение из файла — безобидно.
                    continue
                if target.lstrip("&").isdigit():
                    # Дублирование файлового дескриптора (2>&1).
                    continue
                if target in DEV_OK:
                    continue
                if target.startswith("/dev/"):
                    verdict.merge(
                        Verdict(FORBIDDEN, f"запись в устройство {target}")
                    )
                    continue
                verdict.merge(
                    Verdict(MUTATE, f"запись в файл через {t} {target}", [target])
                )
                continue
            rest.append(t)
            i += 1

        if rest:
            verdict.merge(self._simple_command(rest, depth))
        return verdict

    # ------------------------------------------------------------------ #
    # Простая команда
    # ------------------------------------------------------------------ #

    def _simple_command(self, argv: list, depth: int) -> Verdict:
        # env-присваивания в начале: VAR=x cmd
        k = 0
        while k < len(argv) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", argv[k]):
            k += 1
        argv = argv[k:]
        if not argv:
            return Verdict(READ, "только env-присваивания")

        cmd = argv[0]
        args = argv[1:]

        # Обёртки
        if cmd == "sudo":
            return self._sudo(args, depth)
        if cmd in ("nohup", "exec", "command", "builtin", "nice", "time"):
            if not args:
                return Verdict(READ)
            return self._simple_command(args, depth)
        if cmd == "env":
            return self._simple_command(
                [a for a in args if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", a)] or ["env"],
                depth,
            )
        if cmd == "timeout":
            rest = [a for a in args if not a.startswith("-")]
            if len(rest) >= 2 and re.match(r"^\d+(\.\d+)?[smh]?$", rest[0]):
                return self._simple_command(rest[1:], depth)
            return Verdict(MUTATE, "timeout с нестандартными аргументами")
        if cmd == "stdbuf":
            rest = []
            skip_next = False
            for a in args:
                if skip_next:
                    skip_next = False
                    continue
                if a in ("-o", "-e", "-i"):
                    skip_next = True
                    continue
                if a.startswith("-"):
                    continue
                rest.append(a)
            if not rest:
                return Verdict(READ)
            return self._simple_command(rest, depth)
        if cmd == "busybox":
            if args:
                return self._simple_command([args[0]] + args[1:], depth)
            return Verdict(READ)

        # Командные оболочки: рекурсивно разбираем -c "..."
        if cmd in ("bash", "sh", "dash", "zsh", "ksh"):
            script = self._shell_c_script(args)
            if script is None:
                return Verdict(MUTATE, f"запуск оболочки {cmd} без -c — не разбирается")
            return self.classify(script, depth + 1)
        if cmd == "su":
            return Verdict(MUTATE, "su — не разбирается, требует плана")

        return self._binary(cmd, args)

    def _shell_c_script(self, args: list):
        for j, a in enumerate(args):
            if a in ("-c", "-lc", "-cl", "-vc"):
                if j + 1 < len(args):
                    return args[j + 1]
                return None
        # -c может стоять после других аргументов: bash -l -c "..."
        if "-c" in args:
            j = args.index("-c")
            if j + 1 < len(args):
                return args[j + 1]
        return None

    def _sudo(self, args: list, depth: int) -> Verdict:
        i = 0
        saw_l = False
        while i < len(args):
            a = args[i]
            if not a.startswith("-"):
                break
            if a == "-l":
                saw_l = True
                i += 1
                continue
            if a in ("-i", "-s", "-e", "-E"):
                if a == "-E":
                    i += 1
                    continue
                return Verdict(MUTATE, f"sudo {a} — оболочка/редактирование")
            if a in ("-u", "-g", "-p", "-C", "-R", "-D", "-h", "-T"):
                i += 2
                continue
            if a.startswith("--"):
                name = a.split("=", 1)[0]
                if name in ("--user", "--group", "--host", "--chdir", "--login?",
                            "--preserve-env"):
                    if "=" not in a:
                        i += 2
                    else:
                        i += 1
                    continue
                if name in ("--list",):
                    saw_l = True
                    i += 1
                    continue
                if name in ("--login", "--shell", "--edit"):
                    return Verdict(MUTATE, f"sudo {a} — оболочка/редактирование")
                return Verdict(MUTATE, f"неизвестный флаг sudo {a}")
            return Verdict(MUTATE, f"неизвестный флаг sudo {a}")
        rest = args[i:]
        if not rest:
            if saw_l:
                return Verdict(READ, "sudo -l — список прав")
            return Verdict(MUTATE, "sudo без команды")
        return self._simple_command(rest, depth)

    # ------------------------------------------------------------------ #
    # Диспетчер бинарников
    # ------------------------------------------------------------------ #

    def _binary(self, cmd: str, args: list) -> Verdict:
        cmd = _basename(cmd)

        if cmd == "visudo" and "-c" in args:
            return Verdict(READ, "visudo -c — только проверка синтаксиса sudoers")

        if cmd in FORBIDDEN_BINARIES:
            return Verdict(FORBIDDEN, f"{cmd} запрещён")

        if cmd == "init":
            if any(a in ("0", "6") for a in args):
                return Verdict(FORBIDDEN, "init 0/6 — выключение/перезагрузка")
            return Verdict(MUTATE, "init")

        if cmd == "dd":
            for a in args:
                if a.startswith("of=/dev/") and a[7:] not in ("null", "stdout", "stderr"):
                    return Verdict(FORBIDDEN, f"dd с записью в устройство ({a})")
            return Verdict(MUTATE, "dd меняет данные на диске")

        if cmd in ("rm",):
            return self._rm(args)
        if cmd in ("chmod", "chown", "chgrp", "setfacl", "chattr"):
            return self._recursive_paths(cmd, args)
        if cmd in ("passwd", "userdel", "usermod", "deluser", "delgroup", "chpasswd"):
            positional = [a for a in args if not a.startswith("-")]
            if "root" in positional:
                return Verdict(FORBIDDEN, f"{cmd} для root запрещён")
            return Verdict(MUTATE, f"{cmd} меняет учётные записи")

        if cmd in ("kill", "pkill", "killall"):
            return self._kill(cmd, args)
        if cmd == "ln":
            return Verdict(MUTATE, "ln меняет файловую систему")
        if cmd in ("mv", "cp", "install", "rsync", "touch"):
            targets = [a for a in args if not a.startswith("-")]
            for t in targets:
                if t.startswith("/dev/") and t not in DEV_OK:
                    return Verdict(FORBIDDEN, f"запись в устройство {t}")
            return Verdict(MUTATE, f"{cmd} меняет файлы", targets[-2:])
        if cmd == "mkdir" or cmd == "rmdir" or cmd == "unlink" or cmd == "truncate":
            return Verdict(MUTATE, f"{cmd} меняет файловую систему")

        if cmd == "psql":
            return self._psql(args)
        if cmd.startswith("mysql"):
            return Verdict(MUTATE, "mysql-клиент не классифицируется безопасно")

        if cmd == "systemctl":
            return self._systemctl(args)
        if cmd == "service":
            if len(args) == 2 and args[1] == "status":
                return Verdict(READ)
            return Verdict(MUTATE, "service (не status)")
        if cmd == "journalctl":
            if any(a == "--rotate" or a.startswith("--vacuum") for a in args):
                return Verdict(MUTATE, "journalctl --rotate/--vacuum чистит журнал")
            return Verdict(READ)
        if cmd == "crontab":
            if args == ["-l"]:
                return Verdict(READ)
            return Verdict(MUTATE, "crontab меняет расписание")
        if cmd in ("hostnamectl", "timedatectl", "localectl"):
            if not args or args == ["status"]:
                return Verdict(READ)
            return Verdict(MUTATE, f"{cmd} меняет системные настройки")
        if cmd == "hostname":
            if not args:
                return Verdict(READ)
            return Verdict(MUTATE, "hostname с аргументом меняет имя хоста")
        if cmd == "mount":
            if not args:
                return Verdict(READ)
            return Verdict(MUTATE, "mount с аргументами")
        if cmd == "dmesg":
            if "--console-level" in args or "-c" in args or "--clear" in args:
                return Verdict(MUTATE, "dmesg -c чистит кольцевой буфер")
            return Verdict(READ)
        if cmd == "sysctl":
            if "-w" in args or any("=" in a for a in args):
                return Verdict(MUTATE, "sysctl -w меняет параметры ядра")
            return Verdict(READ)

        if cmd in ("apt", "apt-get"):
            if args and args[0] in ("list", "show", "search", "policy", "depends",
                                    "rdepends", "-v", "--version"):
                return Verdict(READ)
            return Verdict(MUTATE, f"{cmd} меняет пакеты")
        if cmd == "dpkg":
            if args and args[0] in ("-l", "-L", "-s", "-C", "--audit", "--list",
                                    "--status", "--search", "-S",
                                    "--print-architecture"):
                return Verdict(READ)
            return Verdict(MUTATE, "dpkg меняет пакеты")
        if cmd in ("pip", "pip3"):
            if args and args[0] in ("list", "show", "check", "freeze"):
                return Verdict(READ)
            return Verdict(MUTATE, "pip меняет окружение")

        if cmd == "nginx":
            return self._nginx(args)
        if cmd == "curl":
            return self._curl(args)
        if cmd == "wget":
            if any(a in ("-O-", "-qO-", "--output-document=-") for a in args):
                return Verdict(READ, "wget в stdout")
            return Verdict(MUTATE, "wget пишет файл")
        if cmd in ("awk", "gawk", "mawk"):
            script = " ".join(args)
            if "-f" in args:
                return Verdict(MUTATE, "awk -f: код во внешнем файле")
            if _AWK_WRITE_RE.search(script):
                return Verdict(MUTATE, "awk-скрипт пишет в файл/вызывает команды")
            return Verdict(READ)
        if cmd == "sed":
            if any(a in ("-i", "-I") or a.startswith("--in-place") for a in args):
                targets = [a for a in args if not a.startswith("-")]
                return Verdict(MUTATE, "sed -i меняет файл", targets[-1:])
            return Verdict(READ)
        if cmd == "find":
            bad = ("-delete", "-exec", "-execdir", "-ok", "-okdir")
            if any(a in bad or a.startswith(("-fprint", "-fprintf")) for a in args):
                return Verdict(MUTATE, "find с -delete/-exec/-fprint")
            return Verdict(READ)
        if cmd == "xargs":
            return Verdict(MUTATE, "xargs выполняет произвольные команды")

        if cmd == "python" or cmd == "python3" or cmd == "python3.11" or \
                cmd == "python3.12" or cmd == "node" or cmd == "perl" or \
                cmd == "ruby" or cmd == "php":
            return Verdict(MUTATE, f"{cmd} выполняет произвольный код")

        if cmd in READONLY_BINARIES:
            return Verdict(READ)

        # Всё неизвестное — потенциально мутация (fail-safe).
        return Verdict(MUTATE, f"команда {cmd} не входит в белый список чтения")

    # ------------------------------------------------------------------ #
    # Частные правила
    # ------------------------------------------------------------------ #

    def _rm(self, args: list) -> Verdict:
        if "--no-preserve-root" in args:
            return Verdict(FORBIDDEN, "rm --no-preserve-root")
        recursive = False
        force = False
        for a in args:
            if a == "--recursive":
                recursive = True
            elif a == "--force":
                force = True
            elif a.startswith("-") and not a.startswith("--"):
                if "r" in a[1:] or "R" in a[1:]:
                    recursive = True
                if "f" in a[1:]:
                    force = True
        targets = [a for a in args if not a.startswith("-")]
        if recursive and force:
            for t in targets:
                base = t.rstrip("/")
                if base.endswith("/*"):
                    base = base[:-2]
                if t in (".", "..", "*", "~") or self._critical_rm(base):
                    return Verdict(FORBIDDEN, f"rm -rf по критическому пути: {t}")
            return Verdict(MUTATE, "rm -rf (глубокий путь, не системная ветка)", targets)
        return Verdict(MUTATE, "rm меняет файлы", targets)

    @staticmethod
    def _critical_rm(base: str) -> bool:
        """Запрещены корневые каталоги и их ветки первого уровня (/etc, /etc/nginx);
        всё глубже (например /var/log/app или /opt/app/cache) — под план."""
        if base in CRITICAL_PATHS or base == "":
            return True
        parent = base.rsplit("/", 1)[0] or "/"
        return parent in CRITICAL_PATHS

    def _recursive_paths(self, cmd: str, args: list) -> Verdict:
        recursive = False
        for a in args:
            if a == "--recursive":
                recursive = True
            elif a.startswith("-") and not a.startswith("--") and "R" in a[1:]:
                recursive = True
        if recursive:
            positional = [a for a in args if not a.startswith("-")]
            # последняя позиция — цель (для chmod/chown), не путать с MODE/OWNER
            targets = positional[1:] if len(positional) > 1 else positional
            for t in targets:
                base = t.rstrip("/")
                if base.endswith("/*"):
                    base = base[:-2]
                if base in CRITICAL_PATHS or base == "":
                    return Verdict(
                        FORBIDDEN, f"{cmd} -R по критическому пути: {t}"
                    )
        return Verdict(MUTATE, f"{cmd} меняет файловую систему")

    def _kill(self, cmd: str, args: list) -> Verdict:
        skip_value_flags = ("-s", "--signal", "--")
        positional = []
        i = 0
        while i < len(args):
            a = args[i]
            if a in skip_value_flags and cmd == "kill":
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            positional.append(a)
            i += 1
        if "sshd" in " ".join(positional):
            return Verdict(
                FORBIDDEN, "остановка sshd отрежет агенту и людям доступ к серверу"
            )
        if cmd == "kill" and "1" in positional:
            return Verdict(FORBIDDEN, "kill процесса 1 (init)")
        return Verdict(MUTATE, f"{cmd} останавливает процессы")

    def _systemctl(self, args: list) -> Verdict:
        sub = None
        for a in args:
            if not a.startswith("-"):
                sub = a
                break
        if sub is None:
            return Verdict(MUTATE, "systemctl без подкоманды")
        if sub in SYSTEMCTL_FORBIDDEN:
            return Verdict(FORBIDDEN, f"systemctl {sub} — управление всей машиной")
        if sub in SYSTEMCTL_READ:
            return Verdict(READ)
        return Verdict(MUTATE, f"systemctl {sub} меняет состояние сервисов")

    def _nginx(self, args: list) -> Verdict:
        flags = [a for a in args if a.startswith("-")]
        if "-s" in flags or any(a.startswith("--signal") for a in flags):
            return Verdict(MUTATE, "nginx -s (сигнал: stop/reload)")
        value_flags = {"-c", "-p", "-g"}
        ok_flags = {"-t", "-T", "-q", "-i"}
        i = 0
        while i < len(args):
            a = args[i]
            if a in value_flags:
                i += 2
                continue
            if a.startswith("-"):
                if a not in ok_flags and a.split("=", 1)[0] not in value_flags:
                    return Verdict(MUTATE, f"nginx с флагом {a}")
            else:
                return Verdict(MUTATE, "nginx с позиционным аргументом (запуск)")
            i += 1
        return Verdict(READ, "nginx -t/-T — проверка и вывод конфигурации")

    def _curl(self, args: list) -> Verdict:
        mutating_markers = {
            "-d", "--data", "--data-raw", "--data-binary", "--data-urlencode",
            "-F", "--form", "-T", "--upload-file", "-O", "--remote-name",
            "-J", "--remote-header-name", "--upload", "--request-upload",
        }
        output_flags = {"-o", "--output"}
        verbs_mutating = {"POST", "PUT", "DELETE", "PATCH", "PROPPATCH", "MKCOL"}
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("--request", "-X"):
                if i + 1 < len(args) and args[i + 1].upper() in verbs_mutating:
                    return Verdict(MUTATE, f"curl -X {args[i + 1]}")
            if a in output_flags:
                target = args[i + 1] if i + 1 < len(args) else ""
                if target not in DEV_OK:
                    return Verdict(MUTATE, f"curl {a} {target} пишет файл")
                i += 2
                continue
            if a.startswith("--output="):
                target = a.split("=", 1)[1]
                if target not in DEV_OK:
                    return Verdict(MUTATE, f"curl {a} пишет файл")
            if a in mutating_markers or a.split("=", 1)[0] in mutating_markers:
                return Verdict(MUTATE, f"curl {a} отправляет данные/пишет файл")
            i += 1
        return Verdict(READ)

    def _psql(self, args: list) -> Verdict:
        sqls = []
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-c", "--command"):
                if i + 1 >= len(args):
                    return Verdict(MUTATE, "psql -c без SQL")
                sqls.append(args[i + 1])
                i += 2
                continue
            if a.startswith("--command="):
                sqls.append(a.split("=", 1)[1])
                i += 1
                continue
            if a in ("-f", "--file"):
                return Verdict(MUTATE, "psql -f выполняет SQL из файла")
            i += 1
        if not sqls:
            return Verdict(MUTATE, "psql без -c (SQL из stdin) не классифицируется")
        verdict = Verdict()
        for sql in sqls:
            verdict.merge(self._sql(sql))
        return verdict

    def _sql(self, sql: str) -> Verdict:
        s = re.sub(r"--[^\n]*", " ", sql)
        s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
        s = re.sub(r"'([^']|'')*'", "''", s)
        s = re.sub(r'"([^"]|"")*"', '""', s)
        if SQL_FORBIDDEN_RE.search(s):
            return Verdict(
                FORBIDDEN,
                "SQL уничтожает схему/базу целиком (DROP/TRUNCATE/ALTER SYSTEM)",
            )
        verdict = Verdict()
        for stmt in s.split(";"):
            stmt = stmt.strip()
            if not stmt:
                continue
            if stmt.startswith("\\"):
                meta = stmt.split()[0]
                if meta.lower() not in PSQL_READ_META:
                    return Verdict(MUTATE, f"psql-метакоманда {meta} не для чтения")
                continue
            if SQL_MUTATING_RE.search(stmt):
                if re.match(r"^\s*(delete|update)\b", stmt, re.I) and \
                        not re.search(r"\bwhere\b", stmt, re.I):
                    return Verdict(
                        FORBIDDEN, "DELETE/UPDATE без WHERE — удаление/замена всей таблицы"
                    )
                verdict.merge(Verdict(MUTATE, "SQL меняет данные/схему"))
                continue
            verdict.merge(Verdict(READ))
        return verdict

    # ------------------------------------------------------------------ #
    # Исполнение с принуждением
    # ------------------------------------------------------------------ #

    def execute(
        self, command: str, mode: str, task_id, actor: str, executor,
        journal, approved: bool = False, timeout: int = None,
    ) -> ExecResult:
        """Единственная точка выполнения команд на целевом сервере.

        mode: investigating | executing | verify | watcher
        blocked-команды возвращают ExecResult(126, ...) и попадают в журнал.
        """
        verdict = self.classify(command)

        def blocked(reason: str) -> ExecResult:
            journal.event(
                task_id, actor, "command",
                f"[BLOCKED] {reason} | команда: {command}", exit_code=126,
            )
            return ExecResult(126, "", reason)

        if verdict.decision == FORBIDDEN:
            return blocked(f"запрещено guard'ом ({verdict.reason}); команда не будет "
                           f"выполнена даже по одобренному плану")

        if verdict.decision == MUTATE:
            if mode in ("verify", "watcher"):
                return blocked("verify/watcher работают только в режиме чтения")
            if mode != "executing" or not approved:
                return blocked(
                    "мутация без одобренного плана: пока план не одобрен, агент "
                    "только читает сервер"
                )
            if self.backup is not None:
                ok, info = self.backup.ensure_db_backup(task_id, executor, journal)
                if not ok:
                    return blocked(
                        "резервная копия БД не создана — выполнение изменений "
                        f"остановлено ({info})"
                    )
                for path in verdict.file_targets:
                    self.backup.file_backup(task_id, path, executor, journal)

        res = executor.run(command, timeout or self.cmd_timeout)
        journal.event(task_id, actor, "command", command, exit_code=res.exit_code)
        return res
