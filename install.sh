#!/bin/bash
# Flash's installer for macOS and Linux:
#     curl -fsSL https://raw.githubusercontent.com/Natuworkguy/Flash/main/install.sh | bash
# It installs Flash and every program Flash uses, then checks them all.
# Options:
#     --dev                  the dev branch, where changes land before a release
#     --home-assistant       set up Home Assistant too (for lights and other devices)
#     --no-home-assistant    don't ask about Home Assistant
#     --yes                  ask nothing; Home Assistant only with --home-assistant
#     --uninstall            remove Flash (add --purge to delete ~/.flash too)

set -euo pipefail

# --- How it looks -------------------------------------------------------------
# Colour and a spinner in a terminal; plain lines anywhere else (a log, CI).

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; then
    FANCY=1
    BOLD=$'\033[1m'; DIM=$'\033[2m'; RESET=$'\033[0m'
    case "${COLORTERM:-}" in
        truecolor|24bit)
            CLAY=$'\033[38;2;219;123;87m'; GREEN=$'\033[38;2;120;170;110m'
            YELLOW=$'\033[38;2;214;170;90m'; RED=$'\033[38;2;214;100;90m' ;;
        *)
            CLAY=$'\033[38;5;173m'; GREEN=$'\033[38;5;71m'; YELLOW=$'\033[38;5;179m'; RED=$'\033[38;5;167m' ;;
    esac
else
    FANCY=""
    BOLD=""; DIM=""; RESET=""; CLAY=""; GREEN=""; YELLOW=""; RED=""
fi

LOG="$(mktemp "${TMPDIR:-/tmp}/flash-install.XXXXXX")"
STEP=0
STEPS=0
COLUMN=38   # where a step's note starts
NOTES=()    # what didn't work but needn't stop it, said again at the end
# In the installer app (SETUP_WINDOW_DIR set), the steps show in its window and the output goes to the log.
QUIET=""
WINDOW=""
SYSTEM="$(uname -s)"
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

banner() {
    echo ""
    echo "  ${CLAY}${BOLD}Flash${RESET}  ${DIM}by XN Software${RESET}"
    echo ""
}

# A step's line: its mark, its title, then a note in a column of its own.
line() {  # MARK TITLE NOTE
    printf "\r\033[K  %s  %-${COLUMN}s%s\n" "$1" "$2" "${3:+${DIM}$3${RESET}}"
}

# A step: "  ⠹  Installing Flash      5 of 12", its mark a spinner while its
# command runs (its output kept in the log), then a tick, or a "!" and why.
step() {
    STEP=$((STEP + 1))
    CURRENT="$1"
    [ -n "$WINDOW" ] && window_set $((STEP - 1)) run
    echo "" >> "$LOG"
    echo "== $CURRENT" >> "$LOG"
    [ -n "$QUIET" ] && return
    if [ -n "$FANCY" ]; then
        printf "  ${DIM}·${RESET}  %-${COLUMN}s${DIM}%d of %d${RESET}" "$CURRENT" "$STEP" "$STEPS"
    else
        printf "  %d of %d  %s" "$STEP" "$STEPS" "$CURRENT"
    fi
}

# What a step is on now, under its title in the window and in its note here.
on_now() {
    [ -n "$WINDOW" ] && window_set $((STEP - 1)) run "$1"
    [ -n "$QUIET" ] && return
    if [ -n "$FANCY" ]; then
        printf "\r\033[K  ${DIM}·${RESET}  %-${COLUMN}s${DIM}%s${RESET}" "$CURRENT" "$1"
    fi
}

done_ok() {
    local said="${1:-}"
    [ -n "$WINDOW" ] && window_set $((STEP - 1)) ok "$said"
    [ -n "$QUIET" ] && return
    if [ -n "$FANCY" ]; then
        line "${GREEN}✓${RESET}" "$CURRENT" "$said"
    else
        printf " ... done%s\n" "${said:+ ($said)}"
    fi
}

done_warn() {  # WHY [said-already: not said again at the end]
    [ -n "$WINDOW" ] && window_set $((STEP - 1)) warn "$1"
    [ -z "${2:-}" ] && NOTES+=("$1")
    [ -n "$QUIET" ] && return
    if [ -n "$FANCY" ]; then
        line "${YELLOW}!${RESET}" "$CURRENT" "$1"
    else
        printf " ... %s\n" "$1"
    fi
}

fail() {
    if [ -n "$WINDOW" ]; then window_set $((STEP - 1)) fail "$1"; window_fail "$1${2:+ $2}"; fi
    if [ -n "$FANCY" ] && [ -z "$QUIET" ]; then
        line "${RED}✗${RESET}" "$CURRENT" ""
    elif [ -z "$QUIET" ]; then
        printf " ... stopped\n"
    fi
    echo ""
    echo "  ${RED}${BOLD}$1${RESET}"
    [ -n "${2:-}" ] && echo "  $2"
    if [ -s "$LOG" ]; then
        echo ""
        echo "  ${DIM}The last of what happened:${RESET}"
        tail -n 12 "$LOG" | sed "s/^/    ${DIM}/;s/$/${RESET}/"
        echo ""
        echo "  ${DIM}All of it: $LOG${RESET}"
    fi
    KEEP_LOG=1
    exit 1
}

joined() {  # its arguments, with commas between
    local out="" one
    for one in "$@"; do out="${out:+$out, }$one"; done
    printf '%s' "$out"
}

FRAMES=("⠋" "⠙" "⠹" "⠸" "⠼" "⠴" "⠦" "⠧" "⠇" "⠏")

# Runs a command with its output in the log and a spinner while it goes.
quietly() {
    if [ -z "$FANCY" ] || [ -n "$QUIET" ]; then
        "$@" >> "$LOG" 2>&1
        return
    fi
    "$@" >> "$LOG" 2>&1 &
    local pid=$! i=0
    while kill -0 "$pid" 2>/dev/null; do
        printf "\r  ${CLAY}%s${RESET}" "${FRAMES[i++ % 10]}"
        sleep 0.08
    done
    wait "$pid"
}

# Like quietly, but what the command is doing shows live under the step's
# line, a few dim lines that go again once it's done, and in the window
# under the step's title:
#     watching ROWS FEED command...
# FEED reads the step's log so far on stdin and prints the lines to show.
watching() {
    local rows="$1" feed="$2"
    shift 2
    WATCH_FROM=$(( $(wc -c < "$LOG") + 1 ))
    WIDTH=$(( $(tput cols 2>/dev/null || echo 80) - 10 ))
    [ "$WIDTH" -lt 20 ] && WIDTH=20
    if [ -n "$WINDOW" ]; then
        WIDTH=60
        "$@" >> "$LOG" 2>&1 &
        local wpid=$! said="" last=""
        while kill -0 "$wpid" 2>/dev/null; do
            said="$(tail -c +"$WATCH_FROM" "$LOG" 2>/dev/null | "$feed" | tail -n 1)"
            if [ -n "$said" ] && [ "$said" != "$last" ]; then
                window_set $((STEP - 1)) run "$said"
                last="$said"
            fi
            sleep 1
        done
        wait "$wpid"
        return
    fi
    if [ -z "$FANCY" ] || [ -n "$QUIET" ]; then
        "$@" >> "$LOG" 2>&1
        return
    fi
    "$@" >> "$LOG" 2>&1 &
    local pid=$! i=0 n line shown="" drawn=""
    # Room for the lines, then back up to the step's line.
    for ((n = 0; n < rows; n++)); do printf "\n"; done
    printf "\033[%dA" "$rows"
    while kill -0 "$pid" 2>/dev/null; do
        printf "\r  ${CLAY}%s${RESET}" "${FRAMES[i % 10]}"
        if [ $((i % 3)) -eq 0 ]; then
            shown="$(tail -c +"$WATCH_FROM" "$LOG" 2>/dev/null | "$feed" | tail -n "$rows")"
        fi
        if [ "$shown" != "$drawn" ]; then
            n=0
            while IFS= read -r line; do
                printf "\n\033[K     ${DIM}%s${RESET}" "$line"
                n=$((n + 1))
            done <<< "$shown"
            for ((; n < rows; n++)); do printf "\n\033[K"; done
            printf "\033[%dA" "$rows"
            drawn="$shown"
        fi
        i=$((i + 1))
        sleep 0.08
    done
    for ((n = 0; n < rows; n++)); do printf "\n\033[K"; done
    printf "\033[%dA" "$rows"
    wait "$pid"
}

# What pip, or uv under pipx, is up to, a line for each thing it does,
# from its verbose output.
pip_feed() {
    awk -v w="${WIDTH:-70}" '
        function say(t) { print substr(t, 1, w) }
        /^DEBUG Selecting: / { split($3, a, "=="); say("found " a[1] " " a[2]); next }
        /^DEBUG Adding transitive dependency for / {
            t = $0; sub(/^DEBUG Adding transitive dependency for /, "", t); sub(/==[^:]*:/, " needs", t); sub(/\{[^}]*\}/, "", t); sub(/\*$/, "", t); say(t); next }
        /^DEBUG/ || /^pipx >/ || /^warning:/ || /\.metadata/ { next }
        /^creating virtual environment/ { say("making Flash a space of its own"); next }
        /^installing .* from spec/ { say("installing " $2); next }
        /^ *Installing build dependencies: started/ { say("getting what it takes to build Flash"); next }
        /^ *Preparing metadata.*started/ { say("reading what Flash needs"); next }
        /^Collecting / { say("looking at " $2); next }
        /^ *Downloading [^ ]+\.(whl|tar\.gz|zip)/ { split($2, f, "-"); say("downloading " f[1] " " f[2] " " $3 $4); next }
        /^ *Using cached [^ ]+\.whl/ { split($3, f, "-"); say("have " f[1] " " f[2] " already"); next }
        /^ *Building wheel for / && !/finished/ { say("building " $4); next }
        /^Installing collected packages:/ { say("installing " (NF - 3) " packages"); next }
        /^Successfully installed/ { say("installed " (NF - 2) " packages"); next }
        /^Resolved [0-9]+ packages/ || /^Prepared [0-9]+ packages/ || /^Installed [0-9]+ packages/ { say(tolower(substr($0, 1, 1)) substr($0, 2)); next }
        /^ *Building [^ ]+ @/ { say("building " $2); next }
        /^ *Built [^ ]+ @/ { say("built " $2); next }
        /^Downloading [^ ]+ \(/ { say("downloading " $2 " " $3); next }
        /^ Downloaded / { say("downloaded " $2); next }
        /^ \+ / { split($2, a, "=="); say("added " a[1] " " a[2]); next }
    '
}

# What Homebrew or the system's package manager is up to.
system_feed() {
    awk -v w="${WIDTH:-70}" '
        function say(t) { print substr(t, 1, w) }
        /^==> (Downloading|Fetching|Pouring|Installing|Upgrading) / { t = $0; sub(/^==> /, "", t); sub(/ from .*$/, "", t); n = split(t, p, "/"); say(tolower(substr(p[1], 1, 1)) substr(p[1], 2) (n > 1 ? " " p[n] : "")); next }
        /^Get:[0-9]+ / { say("downloading " $5); next }
        /^Unpacking / { say("unpacking " $2); next }
        /^Setting up / { say("setting up " $3); next }
        /^ *Installing *: / { say("installing " $3); next }
        /^\([0-9]+\/[0-9]+\) installing / { say("installing " $3); next }
        /^Retrieving: / { say("downloading " $2); next }
    '
}

# The last line of anything, for a step that has no feed of its own.
last_feed() {
    awk -v w="${WIDTH:-70}" 'NF { last = $0 } END { if (last) print substr(last, 1, w) }'
}

# How many packages pip or uv put in, from the step's log.
packages_installed() {
    tail -c +"$WATCH_FROM" "$LOG" 2>/dev/null | awk '
        /^Installed [0-9]+ packages/ { n += $2 }
        /^Successfully installed/ { n += NF - 2 }
        END { if (n) print n }'
}

# The browser's download as a bar. Playwright says which browser and how
# big it is; how much has come is the size of its file so far, in a
# folder of the installer's own (PW_TMP).
browser_feed() {
    local said title total file bytes
    said="$(awk '
        /^Downloading / { t = $0; sub(/^Downloading /, "", t); sub(/ \(playwright.*$/, "", t); sub(/ from .*$/, "", t); title = t; total = "" }
        /% of [0-9.]+ MiB/ { m = $0; sub(/.*% of /, "", m); sub(/ MiB.*/, "", m); total = m }
        END { print title "|" total }')"
    title="${said%%|*}"
    total="${said##*|}"
    [ -z "$title" ] && { echo "finding the browser"; return; }
    file="$(ls -t "$PW_TMP" 2>/dev/null | head -n 1)"
    bytes=0
    [ -n "$file" ] && bytes=$(wc -c < "$PW_TMP/$file" 2>/dev/null || echo 0)
    if [ -z "$total" ]; then
        echo "$title"
        awk -v b="$bytes" 'BEGIN { printf "%.1f MB\n", b / 1048576 }'
        return
    fi
    [ -n "$WINDOW" ] || echo "$title"
    awk -v b="$bytes" -v t="$total" -v w="${WIDTH:-70}" -v plain="${WINDOW:+1}" 'BEGIN {
        got = b / 1048576; if (got > t) got = t
        f = t > 0 ? got / t : 0
        if (plain) { if (f >= 1) print "unpacking"; else printf "%d%%, %.0f of %.0f MB\n", f * 100, got, t; exit }
        cells = w - 30; if (cells > 32) cells = 32; if (cells < 8) cells = 8
        full = int(f * cells + 0.5); bar = ""
        for (i = 0; i < cells; i++) bar = bar (i < full ? "━" : "─")
        if (f >= 1) printf "%s  unpacking\n", bar
        else printf "%s  %3d%%  %.1f of %.1f MB\n", bar, f * 100, got, t
    }'
}

# The speech models' download, from `flash setup models`.
models_feed() {
    tr '\r' '\n' | awk -v w="${WIDTH:-70}" 'NF { last = $0 } END { if (last) { sub(/^ +/, "", last); print substr(last, 1, w) } }'
}

# A command that may ask for a password (sudo, Ollama's own installer): no
# spinner over the prompt, and its output kept in the log.
asking() {
    # In the installer app there is no terminal to type a password in: sudo asks in a dialog (SUDO_ASKPASS).
    if [ -n "${SUDO_ASKPASS:-}" ] && [ "${1:-}" = "sudo" ]; then
        shift
        set -- sudo -A "$@"
    fi
    if [ -n "$QUIET" ]; then
        [ -n "$WINDOW" ] && window_set $((STEP - 1)) ask "Your password, in the box that opens"
        local status=0
        "$@" >> "$LOG" 2>&1 || status=$?
        [ -n "$WINDOW" ] && window_set $((STEP - 1)) run
        return $status
    fi
    # The step's line keeps a quiet dot, not a frozen spinner, above any prompt.
    if [ -n "$FANCY" ]; then
        printf "\r\033[K  ${DIM}·${RESET}  %-${COLUMN}s${DIM}your password, to install for Flash${RESET}\n" "$CURRENT"
    else
        echo ""
    fi
    "$@" >> "$LOG" 2>&1
}

# sudo's password asked once, up front, so the long installs after it can
# show their progress instead of waiting at a prompt.
SUDO=""
sudo_ready() {
    [ "$(id -u)" -eq 0 ] && { SUDO=""; return 0; }
    command -v sudo >/dev/null 2>&1 || return 1
    SUDO="sudo"
    [ -n "${SUDO_ASKPASS:-}" ] && SUDO="sudo -A"
    sudo -n true 2>/dev/null && return 0
    asking sudo -v
}

# A yes or no, typed at the terminal even when this script came through a
# pipe. No terminal, or --yes: the default.
yes_or_no() {  # QUESTION DEFAULT(y|n)
    local answer=""
    if [ -n "$ASSUME_YES" ] || ! { : < /dev/tty; } 2>/dev/null; then
        [ "$2" = "y" ]
        return
    fi
    printf "  %s ${DIM}%s${RESET} " "$1" "$([ "$2" = "y" ] && echo "[Y/n]" || echo "[y/N]")" > /dev/tty
    read -r answer < /dev/tty || answer=""
    case "$answer" in
        [Yy]*) return 0 ;;
        [Nn]*) return 1 ;;
        *) [ "$2" = "y" ] ;;
    esac
}

uninstall() {
    banner
    echo "  Uninstalling Flash..."
    # flash uninstall turns off its login services, removes the flash://
    # handler and shortcut, then the package. --purge also deletes ~/.flash.
    if command -v flash >/dev/null 2>&1 && \
        flash uninstall --yes $PURGE_FLAG; then
        return
    fi
    if command -v flash >/dev/null 2>&1; then
        echo "  Removing the flash:// URL handler..."
        flash --unregister-url-scheme || true
        echo "  Removing the Flash shortcut..."
        flash --shortcut remove || true
    fi
    if command -v pipx >/dev/null 2>&1; then
        echo "  Uninstalling flash via pipx..."
        pipx uninstall flash || echo "  flash is not installed via pipx."
    else
        echo "  pipx is not installed. Cannot uninstall flash via pipx."
    fi
    if [ -n "$PURGE_FLAG" ]; then
        rm -rf "$HOME/.flash" && echo "  Deleted $HOME/.flash."
    fi
}


BRANCH="main"
UNINSTALL=""
PURGE_FLAG=""
HOME_ASSISTANT=""   # yes, no, or "" to ask
ASSUME_YES=""
for arg in "$@"; do
    case "$arg" in
        --uninstall) UNINSTALL=1 ;;
        --purge) PURGE_FLAG="--purge" ;;
        --dev) BRANCH="dev" ;;
        --home-assistant) HOME_ASSISTANT="yes" ;;
        --no-home-assistant) HOME_ASSISTANT="no" ;;
        --yes|-y) ASSUME_YES=1 ;;
        *) echo "Unknown option: $arg (use --dev, --home-assistant, --no-home-assistant, --yes, --uninstall or --purge)"; exit 1 ;;
    esac
done
if [ -n "$UNINSTALL" ]; then
    uninstall
    rm -f "$LOG"
    exit 0
fi

REPO_URL="https://github.com/Natuworkguy/Flash"
TEMP_DIR="$(mktemp -d)"
REPO_DIR="$TEMP_DIR/flash"
KEEP_LOG=""

cleanup() {
    rm -rf "$TEMP_DIR"
    # Kept only when something went wrong, to look at.
    if [ -z "$KEEP_LOG" ] && [ ${#NOTES[@]} -eq 0 ]; then rm -f "$LOG"; fi
}

trap cleanup EXIT INT TERM

banner
echo "  ${DIM}This installs Flash and every program it uses, then checks them all.${RESET}"
if [ "$BRANCH" = "dev" ]; then
    echo "  ${YELLOW}The dev version${RESET}${DIM}: changes land here before a release.${RESET}"
fi
echo ""

# Home Assistant is only ever set up when it's chosen: here, with a flag,
# or with the box in the installer app.
if [ -z "$HOME_ASSISTANT" ]; then
    if [ -z "${SETUP_WINDOW_DIR:-}" ] && yes_or_no "Set up Home Assistant too, for your lights and other devices?" n; then
        HOME_ASSISTANT="yes"
    else
        HOME_ASSISTANT="no"
    fi
    echo ""
fi

TITLES=()
[ "$SYSTEM" = "Darwin" ] && TITLES+=("Homebrew and Apple's tools")
TITLES+=("Programs Flash uses" "Getting Flash" "Python and pipx" "Installing Flash" "Voice mode"
         "Ollama, for models on this computer" "A browser for page screenshots" "Speech models")
[ "$HOME_ASSISTANT" = "yes" ] && TITLES+=("Home Assistant")
TITLES+=("flash:// links and a Flash shortcut" "Checking everything")
STEPS=${#TITLES[@]}

# The installer app's window shows the steps from here on, when it says where.
open_window() {
    local found=""
    for found in "$SCRIPT_DIR/window/window.sh" "$SCRIPT_DIR/installer/window/window.sh"; do
        [ -n "$SCRIPT_DIR" ] && [ -f "$found" ] && break
        found=""
    done
    [ -n "$found" ] || return 0
    # shellcheck source=/dev/null
    . "$found"
    if window_open "Flash" "#A4502F" "" "${TITLES[@]}"; then
        QUIET=1
    fi
}
[ -n "${SETUP_WINDOW_DIR:-}" ] && open_window

# --- The system's package manager ------------------------------------------------

PM=""
if [ "$SYSTEM" = "Darwin" ]; then
    PM="brew"
elif command -v apt-get >/dev/null 2>&1; then PM="apt"
elif command -v dnf >/dev/null 2>&1; then PM="dnf"
elif command -v pacman >/dev/null 2>&1; then PM="pacman"
elif command -v zypper >/dev/null 2>&1; then PM="zypper"
fi

find_brew() {
    local b
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew /home/linuxbrew/.linuxbrew/bin/brew "$(command -v brew 2>/dev/null || true)"; do
        if [ -n "$b" ] && [ -x "$b" ]; then
            eval "$("$b" shellenv)"
            return 0
        fi
    done
    return 1
}

APT_UPDATED=""
MISSED=()
BREW_LATER=()
# Packages from the system's package manager; "cask:NAME" is a Mac app.
# All of them at once, then one at a time for any that wouldn't go, so one
# missing package never keeps the others out.
install_pkgs() {
    [ $# -gt 0 ] || return 0
    local base=() pkg casks=() formulas=()
    case "$PM" in
        brew)
            for pkg in "$@"; do
                case "$pkg" in cask:*) casks+=("${pkg#cask:}") ;; *) formulas+=("$pkg") ;; esac
            done
            if [ ${#formulas[@]} -gt 0 ] && ! watching 3 system_feed brew install "${formulas[@]}"; then
                for pkg in "${formulas[@]}"; do
                    watching 3 system_feed brew install "$pkg" || MISSED+=("$pkg")
                done
            fi
            for pkg in ${casks[@]+"${casks[@]}"}; do
                watching 3 system_feed brew install --cask "$pkg" || MISSED+=("$pkg")
            done
            return 0 ;;
        apt)
            if [ -z "$APT_UPDATED" ]; then
                on_now "reading the package lists"
                quietly $SUDO apt-get update || true
                APT_UPDATED=1
            fi
            base=($SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y) ;;
        dnf) base=($SUDO dnf install -y) ;;
        pacman) base=($SUDO pacman -S --needed --noconfirm) ;;
        zypper) base=($SUDO zypper --non-interactive install) ;;
        *) MISSED+=("$@"); return 0 ;;
    esac
    if ! watching 3 system_feed "${base[@]}" "$@"; then
        for pkg in "$@"; do
            watching 3 system_feed "${base[@]}" "$pkg" || MISSED+=("$pkg")
        done
    fi
}

# Every program Flash reaches for, and where each comes from:
#     COMMAND|WHERE (any, mac, linux)|Homebrew|apt|dnf|pacman|zypper
# "-" where a system has none; "+" between packages that go together.
PROGRAMS=(
    "git|any|git|git|git|git|git"
    "curl|linux|-|curl|curl|curl|curl"
    "pipx|any|pipx|pipx|pipx|python-pipx|python3-pipx"
    "ffmpeg|any|ffmpeg|ffmpeg|ffmpeg|ffmpeg|ffmpeg"
    "mpv|any|mpv|mpv|mpv|mpv|mpv"
    "yt-dlp|any|yt-dlp|yt-dlp|yt-dlp|yt-dlp|yt-dlp"
    "pdftotext|any|poppler|poppler-utils|poppler-utils|poppler|poppler-tools"
    "convert|any|imagemagick|imagemagick|ImageMagick|imagemagick|ImageMagick"
    "soffice|any|cask:libreoffice|libreoffice-writer+libreoffice-calc+libreoffice-impress|libreoffice-writer+libreoffice-calc+libreoffice-impress|libreoffice-fresh|libreoffice-writer+libreoffice-calc+libreoffice-impress"
    "llama-server|any|llama.cpp|-|-|-|-"
    "notify-send|linux|-|libnotify-bin|libnotify|libnotify|libnotify-tools"
    "secret-tool|linux|-|libsecret-tools|libsecret|libsecret|libsecret-tools"
    "playerctl|linux|-|playerctl|playerctl|playerctl|playerctl"
    "xdotool|linux|-|xdotool|xdotool|xdotool|xdotool"
    "lp|linux|-|cups-client|cups-client|libcups|cups-client"
    "bwrap|linux|-|bubblewrap|bubblewrap|bubblewrap|bubblewrap"
)

have() {  # a program, found on the PATH or where its Mac app keeps it
    case "$1" in
        soffice)
            command -v soffice >/dev/null 2>&1 || command -v libreoffice >/dev/null 2>&1 || \
                [ -x /Applications/LibreOffice.app/Contents/MacOS/soffice ] ;;
        convert) command -v convert >/dev/null 2>&1 || command -v magick >/dev/null 2>&1 ;;
        *) command -v "$1" >/dev/null 2>&1 ;;
    esac
}

field_for() {  # the package column for this system, from a PROGRAMS row
    local row="$1" n
    case "$PM" in brew) n=3 ;; apt) n=4 ;; dnf) n=5 ;; pacman) n=6 ;; zypper) n=7 ;; *) echo "-"; return ;; esac
    echo "$row" | cut -d'|' -f"$n"
}

applies() {  # whether a PROGRAMS row is for this system
    case "$(echo "$1" | cut -d'|' -f2)" in
        any) return 0 ;;
        mac) [ "$SYSTEM" = "Darwin" ] ;;
        linux) [ "$SYSTEM" = "Linux" ] ;;
    esac
}

python_ok() {  # a Python 3.10 or newer
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

find_python() {
    local p
    for p in python3.13 python3.12 python3.11 python3.10 python3 python; do
        if command -v "$p" >/dev/null 2>&1 && python_ok "$p"; then
            command -v "$p"
            return 0
        fi
    done
    for p in /opt/homebrew/bin/python3 /usr/local/bin/python3; do
        [ -x "$p" ] && python_ok "$p" && { echo "$p"; return 0; }
    done
    return 1
}

# --- 1. Homebrew and Apple's tools (a Mac) ---------------------------------------
# Apple's command line tools build Flash's Mac helpers and bring git;
# Homebrew brings every other program.

if [ "$SYSTEM" = "Darwin" ]; then
    step "Homebrew and Apple's tools"
    said=()
    if ! xcode-select -p >/dev/null 2>&1; then
        if find_brew; then
            # Homebrew is here, so the tools come through Apple's own installer.
            xcode-select --install >> "$LOG" 2>&1 || true
            [ -n "$WINDOW" ] && window_set $((STEP - 1)) ask "Choose Install in the window that opened"
            on_now "choose Install in the window that opened"
            waited=0
            until xcode-select -p >/dev/null 2>&1; do
                sleep 5
                waited=$((waited + 5))
                [ "$waited" -gt 3600 ] && fail "Apple's command line tools didn't install." \
                    "Run xcode-select --install, then this installer again."
            done
            [ -n "$WINDOW" ] && window_set $((STEP - 1)) run
        fi
        said+=("Apple's tools installed")
    fi
    if find_brew; then
        said+=("Homebrew already here")
    else
        command -v curl >/dev/null 2>&1 || fail "Homebrew needs curl, and it's missing."
        on_now "your password, to install Homebrew"
        sudo_ready || fail "Homebrew needs your password, and it wasn't given." \
            "Run this installer again and type your Mac's password when it asks."
        BREW_SCRIPT="$TEMP_DIR/brew-install.sh"
        quietly curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh -o "$BREW_SCRIPT" || \
            fail "Couldn't download Homebrew's installer." "Check your internet connection and try again."
        # Homebrew's own installer also brings Apple's tools when they're missing.
        watching 3 last_feed env NONINTERACTIVE=1 /bin/bash "$BREW_SCRIPT" || \
            fail "Homebrew didn't install." "Its own words are below; https://brew.sh has more."
        find_brew || fail "Homebrew installed, but it can't be found." "Open a new terminal and run this installer again."
        xcode-select -p >/dev/null 2>&1 || fail "Apple's command line tools didn't install." \
            "Run xcode-select --install, then this installer again."
        said=("installed")
    fi
    done_ok "$(joined "${said[@]}")"
elif [ "$PM" = "" ]; then
    find_brew || true
fi

# --- 2. The programs Flash uses ---------------------------------------------------

step "Programs Flash uses"
WANTED=()
HERE_ALREADY=0
for row in "${PROGRAMS[@]}"; do
    applies "$row" || continue
    cmd="${row%%|*}"
    if have "$cmd"; then
        HERE_ALREADY=$((HERE_ALREADY + 1))
        continue
    fi
    pkgs="$(field_for "$row")"
    # A program the system's packages lack can still come from Homebrew, when it's here.
    if [ "$pkgs" = "-" ] && [ "$PM" != "brew" ] && command -v brew >/dev/null 2>&1; then
        brew_pkg="$(echo "$row" | cut -d'|' -f3)"
        [ "$brew_pkg" != "-" ] && [ "${brew_pkg#cask:}" = "$brew_pkg" ] && BREW_LATER+=("$brew_pkg")
        continue
    fi
    [ "$pkgs" = "-" ] && continue
    for p in $(echo "$pkgs" | tr '+' ' '); do WANTED+=("$p"); done
done
# Python itself, when there's none new enough.
if ! find_python >/dev/null; then
    case "$PM" in
        brew) WANTED+=("python@3.12") ;;
        apt) WANTED+=("python3" "python3-venv") ;;
        dnf|zypper) WANTED+=("python3") ;;
        pacman) WANTED+=("python") ;;
    esac
fi
# What voice mode listens and speaks through, on Linux.
if [ "$SYSTEM" = "Linux" ] && ! { ldconfig -p 2>/dev/null | grep -q libportaudio; }; then
    case "$PM" in
        apt|zypper) WANTED+=("libportaudio2") ;;
        dnf|pacman) WANTED+=("portaudio") ;;
    esac
fi
BEFORE_MISSED=0
if [ ${#WANTED[@]} -gt 0 ]; then
    if [ "$PM" = "" ]; then
        MISSED+=("${WANTED[@]}")
    elif [ "$PM" = "brew" ] || sudo_ready; then
        install_pkgs "${WANTED[@]}"
    else
        MISSED+=("${WANTED[@]}")
    fi
fi
if [ ${#BREW_LATER[@]} -gt 0 ]; then
    PM_WAS="$PM"; PM="brew"
    install_pkgs "${BREW_LATER[@]}"
    PM="$PM_WAS"
fi
# What's here now, by the programs themselves rather than the packages.
HERE_NOW=0
STILL_ABSENT=()
for row in "${PROGRAMS[@]}"; do
    applies "$row" || continue
    cmd="${row%%|*}"
    if have "$cmd"; then
        HERE_NOW=$((HERE_NOW + 1))
    elif [ "$(field_for "$row")" != "-" ] || command -v brew >/dev/null 2>&1; then
        STILL_ABSENT+=("$cmd")
    fi
done
INSTALLED_NOW=$((HERE_NOW - HERE_ALREADY))
if [ ${#STILL_ABSENT[@]} -gt 0 ]; then
    if [ "$PM" = "" ]; then
        done_warn "No package manager found: install $(joined "${STILL_ABSENT[@]}") yourself."
    elif [ "$INSTALLED_NOW" -gt 0 ]; then
        done_warn "$INSTALLED_NOW installed; these wouldn't install: $(joined "${STILL_ABSENT[@]}"). Flash works without them, minus what they do."
    else
        done_warn "These wouldn't install: $(joined "${STILL_ABSENT[@]}"). Flash works without them, minus what they do."
    fi
elif [ "$INSTALLED_NOW" -gt 0 ]; then
    done_ok "$INSTALLED_NOW installed, $HERE_ALREADY already here"
else
    done_ok "all $HERE_ALREADY already here"
fi

# --- 3. Flash's code --------------------------------------------------------------

step "Getting Flash"
if command -v git >/dev/null 2>&1 && quietly git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$REPO_DIR"; then
    COMMIT="$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || true)"
else
    # No git: the same code as a download.
    rm -rf "$REPO_DIR"
    mkdir -p "$REPO_DIR"
    command -v curl >/dev/null 2>&1 || fail "Couldn't download Flash: git and curl are both missing."
    quietly sh -c "curl -fsSL '$REPO_URL/archive/refs/heads/$BRANCH.tar.gz' | tar -xz -C '$REPO_DIR' --strip-components 1" || \
        fail "Couldn't download Flash." "Check your internet connection and try again."
    COMMIT=""
fi
[ -f "$REPO_DIR/pyproject.toml" ] || fail "Flash's download is missing after getting it."
cd "$REPO_DIR"
done_ok "the $BRANCH version"

# --- 4. Python and pipx -----------------------------------------------------------

step "Python and pipx"
PYTHON="$(find_python)" || fail "Python 3.10 or newer isn't installed, and it couldn't be installed." \
    "Install it from https://www.python.org/downloads/ and run this again."
if ! command -v pipx >/dev/null 2>&1; then
    # pipx keeps Flash in a space of its own, away from the system's Python.
    quietly "$PYTHON" -m pip install --user pipx || \
        quietly "$PYTHON" -m pip install --user --break-system-packages pipx || \
        fail "Couldn't install pipx." "See https://pipx.pypa.io/latest/how-to/install-pipx.html, then run this again."
    PIPX=("$PYTHON" -m pipx)
else
    PIPX=(pipx)
fi
quietly "${PIPX[@]}" ensurepath --force || true
done_ok "$("$PYTHON" --version 2>&1)"

# --- 5. Flash itself --------------------------------------------------------------

step "Installing Flash"
# Install (or reinstall, if already present) flash from this repo
watching 5 pip_feed "${PIPX[@]}" install --verbose --force --python "$PYTHON" "$REPO_DIR" || \
    fail "Couldn't install Flash." "The details are below."
FLASH_PACKAGES="$(packages_installed)"
PIPX_BIN_DIR="$("${PIPX[@]}" environment --value PIPX_BIN_DIR 2>/dev/null || echo "$HOME/.local/bin")"
PIPX_VENVS="$("${PIPX[@]}" environment --value PIPX_LOCAL_VENVS 2>/dev/null || echo "")"
VENV_PYTHON="$PIPX_VENVS/flash/bin/python"
FLASH_BIN="$PIPX_BIN_DIR/flash"
if [ ! -x "$FLASH_BIN" ]; then
    FLASH_BIN="flash"
fi
FLASH_VERSION="$("$FLASH_BIN" --version 2>/dev/null || echo "Flash")"
# Which branch and commit this is, so `flash --update` keeps to the same branch.
mkdir -p "$HOME/.flash"
printf '{"branch": "%s", "commit": "%s"}\n' "$BRANCH" "$COMMIT" \
    > "$HOME/.flash/install.json" 2>/dev/null || true
done_ok "$FLASH_VERSION${FLASH_PACKAGES:+, $FLASH_PACKAGES packages}"

# --- 6. Voice -----------------------------------------------------------------------

step "Voice mode"
# What listening and speaking need, then the voices and listening models
# that sound and hear best. On a Mac with Apple silicon, Parakeet listens
# by default: the most accurate and quickest, on the GPU through MLX.
VOICE_CORE="sounddevice vosk piper-tts"
VOICE_MORE="kokoro-onnx ptts moonshine-voice"
if [ "$SYSTEM" = "Darwin" ] && [ "$(uname -m)" = "arm64" ]; then
    VOICE_MORE="$VOICE_MORE parakeet-mlx"
fi
# `inject` leaves a package that is already in the venv at whatever
# version it was, so the forced reinstall behind it is what actually
# moves one. `runpip` hands its arguments straight to pip, so the
# subcommand here is `install`, not `pip install`.
# shellcheck disable=SC2086
if watching 5 pip_feed "${PIPX[@]}" inject --verbose flash $VOICE_CORE &&
    watching 5 pip_feed "${PIPX[@]}" runpip flash install --upgrade --force-reinstall $VOICE_CORE; then
    voice_ok=1
else
    voice_ok=""
fi
# Each of the better voices on its own, so one that won't build on this
# computer never keeps the others out.
VOICE_MISSED=()
for pkg in $VOICE_MORE; do
    on_now "adding $pkg"
    watching 5 pip_feed "${PIPX[@]}" inject --verbose flash "$pkg" || VOICE_MISSED+=("$pkg")
done
if [ -z "$voice_ok" ]; then
    done_warn "Voice mode stays off until its packages install (run: flash --update)."
elif [ ${#VOICE_MISSED[@]} -gt 0 ]; then
    VOICE_SAID=""
    for pkg in "${VOICE_MISSED[@]}"; do
        case "$pkg" in
            kokoro-onnx) pkg="Kokoro voices" ;;
            ptts) pkg="Phonon voices" ;;
            moonshine-voice) pkg="Moonshine listening" ;;
            parakeet-mlx) pkg="Parakeet listening" ;;
        esac
        VOICE_SAID="${VOICE_SAID:+$VOICE_SAID, }$pkg"
    done
    done_warn "Ready, without $VOICE_SAID (they wouldn't install here)."
else
    done_ok "listening and speaking, every voice"
fi

# --- 7. Ollama ----------------------------------------------------------------------

# Install Ollama only when it is missing. Reinstalling over an existing
# install wipes the models and data already on the machine, so an existing
# ollama on PATH is always left exactly as it is.
step "Ollama, for models on this computer"
if command -v ollama >/dev/null 2>&1; then
    done_ok "already here"
else
    ollama_ok=""
    if [ "$SYSTEM" = "Darwin" ]; then
        if watching 3 system_feed brew install ollama; then
            ollama_ok=1
            # Running, now and after a restart, so Flash finds it.
            quietly brew services start ollama || true
        fi
    elif command -v curl >/dev/null 2>&1; then
        OLLAMA_SCRIPT="$TEMP_DIR/ollama-install.sh"
        if quietly curl -fsSL https://ollama.com/install.sh -o "$OLLAMA_SCRIPT"; then
            if [ -n "$SUDO" ] || sudo_ready; then :; fi
            watching 3 last_feed sh "$OLLAMA_SCRIPT" && ollama_ok=1
        fi
    fi
    # Flash can also use a remote Ollama server or hosted models, so a
    # missing local one never stops the install.
    if [ -n "$ollama_ok" ]; then
        done_ok "installed"
    else
        done_warn "Not installed: get it from https://ollama.com/download, or use hosted models."
    fi
fi

# --- 8. The browser for screenshots -------------------------------------------------

step "A browser for page screenshots"
PW_TMP="$TEMP_DIR/browser"
mkdir -p "$PW_TMP"
browser_ok=""
if [ -x "$VENV_PYTHON" ]; then
    # On Linux the browser needs a few of the system's libraries too.
    if [ "$SYSTEM" = "Linux" ] && { [ -n "$SUDO" ] || [ "$(id -u)" -eq 0 ]; }; then
        on_now "the libraries it needs"
        quietly $SUDO "$VENV_PYTHON" -m playwright install-deps chromium || true
    fi
    watching 2 browser_feed env TMPDIR="$PW_TMP" "$VENV_PYTHON" -m playwright install chromium && browser_ok=1
fi
if [ -n "$browser_ok" ]; then
    done_ok
else
    done_warn "Screenshots stay off until it downloads (run: flash --update)."
fi

# --- 9. Speech models ---------------------------------------------------------------

step "Speech models"
# Downloaded now, so voice mode is ready the first time it's turned on.
if [ -n "$voice_ok" ] && watching 1 models_feed "$FLASH_BIN" setup models; then
    done_ok "ready to listen and speak"
else
    done_warn "They download the first time you use voice mode."
fi

# --- 10. Home Assistant, when chosen ------------------------------------------------

HA_NOTE=""
ha_flash() {  # flash setup home-assistant, in the docker group when it's new to this login
    if [ -n "${DOCKER_GROUP_NEW:-}" ] && command -v sg >/dev/null 2>&1; then
        local quoted
        quoted="$(printf '%q ' "$FLASH_BIN" setup home-assistant "$@")"
        sg docker -c "$quoted"
    else
        "$FLASH_BIN" setup home-assistant "$@"
    fi
}

docker_works() {
    if [ -n "${DOCKER_GROUP_NEW:-}" ] && command -v sg >/dev/null 2>&1; then
        sg docker -c "docker info" >/dev/null 2>&1
    else
        docker info >/dev/null 2>&1
    fi
}

if [ "$HOME_ASSISTANT" = "yes" ]; then
    step "Home Assistant"
    on_now "looking for one on this network"
    # One already running, here or on the network, is used as it is.
    if quietly "$FLASH_BIN" setup home-assistant --no-account < /dev/null; then
        HA_FOUND=1
    else
        HA_FOUND=""
    fi
    if [ -z "$HA_FOUND" ]; then
        # None: it runs here, in Docker.
        if ! command -v docker >/dev/null 2>&1; then
            on_now "installing Docker"
            if [ "$SYSTEM" = "Darwin" ]; then
                sudo_ready || true
                watching 3 system_feed brew install --cask docker-desktop || \
                    watching 3 system_feed brew install --cask docker || true
            elif sudo_ready; then
                case "$PM" in
                    apt) install_pkgs docker.io ;;
                    dnf) install_pkgs moby-engine || install_pkgs docker ;;
                    pacman|zypper) install_pkgs docker ;;
                esac
            fi
        fi
        if [ "$SYSTEM" = "Linux" ] && command -v docker >/dev/null 2>&1; then
            quietly $SUDO systemctl enable --now docker || true
            if ! docker info >/dev/null 2>&1 && ! id -nG | grep -qw docker; then
                quietly $SUDO usermod -aG docker "$(id -un)" && DOCKER_GROUP_NEW=1
            fi
        fi
        if [ "$SYSTEM" = "Darwin" ] && command -v docker >/dev/null 2>&1 && ! docker info >/dev/null 2>&1; then
            # Docker's app asks to accept its terms the first time; that's yours to do.
            open -a Docker >> "$LOG" 2>&1 || true
            [ -n "$WINDOW" ] && window_set $((STEP - 1)) ask "Open Docker and accept its terms to go on"
            on_now "open Docker and accept its terms to go on"
            waited=0
            until docker info >/dev/null 2>&1 || [ "$waited" -gt 900 ]; do
                sleep 5
                waited=$((waited + 5))
            done
            [ -n "$WINDOW" ] && window_set $((STEP - 1)) run
        fi
        if ! command -v docker >/dev/null 2>&1; then
            done_warn "Docker didn't install, so Home Assistant didn't either. Install Docker, then run: flash setup home-assistant"
        elif ! docker_works; then
            done_warn "Docker isn't running yet. Start it, then run: flash setup home-assistant"
        else
            on_now "downloading Home Assistant (about 1.5 GB)"
            if watching 3 last_feed ha_flash --here --no-account < /dev/null; then
                HA_FOUND=1
            else
                done_warn "Home Assistant didn't start. Run flash setup home-assistant to see why."
            fi
        fi
    fi
    if [ -n "$HA_FOUND" ]; then
        if [ -z "$QUIET" ] && { : < /dev/tty; } 2>/dev/null && [ -z "$ASSUME_YES" ]; then
            # Its account, here and now: made, or signed in to.
            line "${GREEN}✓${RESET}" "$CURRENT" "running"
            echo ""
            ha_flash < /dev/tty || NOTES+=("Home Assistant isn't connected yet: run flash setup home-assistant.")
            echo ""
        else
            HA_NOTE="Finish Home Assistant in Flash: Settings, Connectors, Smart home, Set up for me."
            done_ok "running; connect it in Flash's settings"
        fi
    fi
fi

# --- 11. Links and the shortcut -----------------------------------------------------

step "flash:// links and a Flash shortcut"
# The flash:// URL handler (unsupported on macOS, and harmless to skip
# anywhere else), and a Flash shortcut (an app in ~/Applications on a Mac,
# an applications menu entry on Linux): Flash as an app of its own, started
# if it is not running. Neither ever fails the install.
links_ok=1
quietly "$FLASH_BIN" --register-url-scheme || links_ok=""
quietly "$FLASH_BIN" --shortcut || links_ok=""
if [ -n "$links_ok" ]; then
    done_ok
else
    done_warn "Not all set up; Flash works without them."
fi

# --- 12. Everything, checked --------------------------------------------------------

step "Checking everything"
ABSENT=()
for row in "${PROGRAMS[@]}"; do
    applies "$row" || continue
    cmd="${row%%|*}"
    # One no package here brings, and no Homebrew to bring it, isn't counted.
    [ "$(field_for "$row")" = "-" ] && [ "$PM" != "brew" ] && ! command -v brew >/dev/null 2>&1 && continue
    have "$cmd" || ABSENT+=("$cmd")
done
[ "$SYSTEM" = "Darwin" ] && ! command -v swiftc >/dev/null 2>&1 && ABSENT+=("swiftc")
"$FLASH_BIN" --version >/dev/null 2>&1 || ABSENT+=("flash")
if [ -n "$voice_ok" ] && [ -x "$VENV_PYTHON" ] && ! "$VENV_PYTHON" -c "import vosk, piper, sounddevice" >> "$LOG" 2>&1; then
    ABSENT+=("voice packages")
fi
if [ ${#ABSENT[@]} -eq 0 ]; then
    done_ok "everything is here"
else
    # Said once at the end, when it's only what the programs step said already.
    if [ ${#STILL_ABSENT[@]} -gt 0 ] && [ "$(joined "${ABSENT[@]}")" = "$(joined "${STILL_ABSENT[@]}")" ]; then
        done_warn "Still missing: $(joined "${ABSENT[@]}")." said
    else
        done_warn "Still missing: $(joined "${ABSENT[@]}"). Run flash doctor for what each does."
    fi
fi

# --- Done ---------------------------------------------------------------------------

DONE_NOTE="Type flash in a new terminal, or open Flash from your apps."
[ -n "$HA_NOTE" ] && DONE_NOTE="$DONE_NOTE $HA_NOTE"

if [ -n "$QUIET" ]; then
    window_done "$DONE_NOTE" "$FLASH_BIN" --web
    echo "  ${GREEN}✓${RESET}  ${BOLD}$FLASH_VERSION is installed.${RESET}  ${DIM}Start it with: flash${RESET}"
    exit 0
fi

echo ""
echo "  ${GREEN}${BOLD}$FLASH_VERSION is ready.${RESET}"
echo ""
echo "    ${CLAY}flash${RESET}          ${DIM}in a terminal${RESET}"
echo "    ${CLAY}flash --web${RESET}    ${DIM}in your browser${RESET}"
echo "    ${CLAY}/voice on${RESET}      ${DIM}inside Flash, to talk to it${RESET}"
[ -n "$HA_NOTE" ] && { echo ""; echo "  $HA_NOTE"; }

case ":$PATH:" in
    *":$PIPX_BIN_DIR:"*)
        ;;
    *)
        echo ""
        echo "  ${YELLOW}Open a new terminal first${RESET}, or run this to use it in this one:"
        echo "      export PATH=\"$PIPX_BIN_DIR:\$PATH\""
        ;;
esac

if [ ${#NOTES[@]} -gt 0 ]; then
    echo ""
    echo "  ${DIM}Worth knowing:${RESET}"
    for note in "${NOTES[@]}"; do
        echo "  ${YELLOW}·${RESET} $note"
    done
    echo "  ${DIM}Details: $LOG${RESET}"
fi
echo ""
