#!/bin/bash
# install.sh PILNK_IMAGE=1, update.sh PILNK_UPDATE_NO_RESTART=1,
# pilnkradio-install.sh PILNKRADIO_SKIP_CONFIG=1. Everything external is faked;
# nothing reaches the host (sudo, apt, pip, git, wget, curl, systemctl are fakes).
. "$(dirname "$0")/lib.sh"

# ---------- install.sh harness ----------
# run_install [env...]: runs a COPY of install.sh (beside a stub pilnk-hw-setup.sh
# that only logs) under a pty (install.sh insists on /dev/tty). Sets RC, TTYOUT.
run_install() {
  mkroot
  export HOME="$ROOT/home" USER=pilnk TERM=dumb
  mkdir -p "$HOME" "$ROOT/inst" "$ROOT/tee" "$ROOT/varlib/state"
  # Part B phase 2: where install.sh looks for an existing unit, the new
  # account's home, and root's copy. INST_UNIT_USER=x: an existing node whose
  # pilnk.service runs as x. INST_SWITCHED=1: root's first sync switched.
  export PILNK_SERVICE_FILE="$ROOT/etc/pilnk.service" PILNK_SVC_HOME="$ROOT/svchome" PILNK_ROOT_BASE="$ROOT/varlib"
  mkdir -p "$ROOT/etc"
  [ -n "${INST_UNIT_USER:-}" ] && printf '[Service]\nUser=%s\n' "$INST_UNIT_USER" > "$PILNK_SERVICE_FILE"
  if [ -n "${INST_SWITCHED:-}" ]; then
    printf '{"src": "signed", "switched": true, "version": "9.9.9"}\n' > "$ROOT/varlib/state/status.json"
    mkdir -p "$ROOT/varlib/current"; printf '#!/bin/bash\n' > "$ROOT/varlib/current/pilnkradio-install.sh"
  fi
  [ -n "${INST_BUILD_CLONE:-}" ] && mkdir -p "$HOME/pilnk/.git"
  fakebin getent 'exit 0'
  fakebin id 'case "$*" in "-u") echo 1000;; "-un") echo pilnk;; "-u pilnk-svc") [ -n "${INST_SVC_EXISTS:-}" ] && echo 990 || exit 1;; *) /usr/bin/id "$@";; esac'
  fakebin useradd ''; fakebin usermod ''; fakebin gpasswd ''
  cp "$REPO/install.sh" "$ROOT/inst/install.sh"
  cat > "$ROOT/hw-stub.sh" <<'STUB'
hw_decide() { echo "pilnk-hw-setup.sh hw_decide" >> "$CALLS"
  DECODER_MODE=rtlsdr; ADSB_SERIAL=00000001; VHF_SERIAL=""; AIRCRAFT_JSON_PATH=/run/readsb/aircraft.json; SVC_AFTER=readsb.service; }
hw_pin_readsb() { echo "pilnk-hw-setup.sh hw_pin_readsb" >> "$CALLS"; }
hw_dashboard_port() { echo "pilnk-hw-setup.sh hw_dashboard_port" >> "$CALLS"; DASHBOARD_PORT=5000; }
STUB
  # INST_NO_HELPER=1: nothing beside install.sh (curl | bash), so it fetches the
  # helper with curl; the fake curl writes the stub to the -o file
  [ -n "${INST_NO_HELPER:-}" ] || cp "$ROOT/hw-stub.sh" "$ROOT/inst/pilnk-hw-setup.sh"
  fakebin clear ''; fakebin wget ''; fakebin apt-get ''; fakebin pip3 ''; fakebin pip ''
  fakebin curl 'o=""; p=""; for a; do [ "$p" = -o ] && o=$a; p=$a; done; [ -n "$o" ] && cp "$ROOT/hw-stub.sh" "$o"; true'
  fakebin hostname 'echo 192.0.2.7'
  fakebin sudo 'case "$1" in tee) mkdir -p "$ROOT/tee"; cat > "$ROOT/tee/$(basename "${@: -1}")";;
    -u) shift 2; [ "$1" = -H ] && shift; exec "$@";; esac'
  fakebin git 'case "$1" in clone) d="${@: -1}"; mkdir -p "$d"
      (cd "$REPO" && tar cf - --exclude=.git --exclude=.superpowers .) | tar xf - -C "$d"
      for s in pilnkradio-install.sh bootstrap-selfheal.sh; do
        printf "#!/bin/bash\necho \"$s SKIP_CONFIG=\${PILNKRADIO_SKIP_CONFIG:-} NONINTERACTIVE=\${PILNKRADIO_NONINTERACTIVE:-}\" >> \"\$CALLS\"\n" > "$d/$s"; done;; esac'
  export REPO
  TTYOUT=$(printf 'y\n\n\n' | env "$@" python3 -c 'import pty,sys,os
sys.exit(os.waitstatus_to_exitcode(pty.spawn(["bash","'"$ROOT"'/inst/install.sh"])))' 2>&1)
  RC=$?
}
calls() { cat "$CALLS"; }

# ---------- image mode (Part B phase 2, Task 13: pilnk-svc, root copy filled) ----------
# The build card runs install.sh as its login user pilnk from the build clone
# at ~/pilnk: that clone must not make the image a legacy install.
INST_SWITCHED=1 INST_BUILD_CLONE=1 run_install PILNK_IMAGE=1 PILNK_IMAGE_REF=0123456789abcdef0123456789abcdef01234567
SVCH="$ROOT/svchome"
ok "img_ref: app clone put on the build commit before root runs anything from it" \
   'a=$(calls | grep -n "^sudo -u pilnk-svc -H git -C $SVCH/pilnk checkout -q -B main 0123456789abcdef0123456789abcdef01234567$" | head -1 | cut -d: -f1); b=$(calls | grep -n "rootsync.sh --install-self$" | head -1 | cut -d: -f1); [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ]'
ok "image: exit 0"                         '[ $RC -eq 0 ]'
ok "img_pilnk_svc_owns_app: account created" 'calls | grep -qx "sudo useradd --system --home-dir $SVCH --create-home --shell /usr/sbin/nologin pilnk-svc"'
ok "img_pilnk_svc_owns_app: cloned as pilnk-svc" 'calls | grep -q "^sudo -u pilnk-svc -H git clone -q https://github.com/slingb1ade/PiLNK.git $SVCH/pilnk$"'
ok "img_pilnk_svc_owns_app: unit User=pilnk-svc" 'grep -qx "User=pilnk-svc" "$ROOT/tee/pilnk.service" && grep -qx "WorkingDirectory=$SVCH/pilnk" "$ROOT/tee/pilnk.service"'
ok "img_pilnk_svc_owns_app: build clone untouched" '[ ! -e "$HOME/pilnk/config.json" ] && [ ! -e "$HOME/pilnk/.gitignore" ]'
ok "image: config.json byte-equal to template, in the app folder" 'cmp -s "$SVCH/pilnk/config.json" "$REPO/image/config.template.json"'
ok "img_root_copy: install-self then a sync" 'calls | grep -qx "sudo bash $SVCH/pilnk/rootsync.sh --install-self" && calls | grep -qx "sudo /usr/local/lib/pilnk/rootsync"'
ok "image: no systemctl start/restart/enable/reset-failed of pilnk" '! calls | grep -Eq "systemctl.*(enable|start|restart|reset-failed).* pilnk( |$)"'
ok "image: no pilnk-hw-setup.sh call"      '! calls | grep -q "pilnk-hw-setup"'
ok "image: no bootstrap-selfheal.sh"       '! calls | grep -q "bootstrap-selfheal"'
ok "image: engine built by root s own unit" 'calls | grep -qx "sudo systemctl start pilnk-audio-build" && ! calls | grep -q "pilnkradio-install.sh"'
ok "image: no owner sudoers of its own"   '! calls | grep -q "pilnk-ota"'
ok "image: template exact contents"        '[ "$(cat "$REPO/image/config.template.json")" = "{\"auto_update\": true, \"aircraft_json_path\": \"/run/readsb/aircraft.json\", \"vhf_serial\": \"\", \"dashboard_port\": 5000}" ]'
ok "image: readsb installed (unpinned) then disabled" 'calls | grep -q "^sudo bash -c" && calls | grep -q "^sudo systemctl disable --now readsb$"'
ok "image: pilnk.service written"          'grep -q "^ExecStart=.*app.py" "$ROOT/tee/pilnk.service"'
ok "image: no Ready-to-install prompt"     '! printf "%s" "$TTYOUT" | grep -q "Ready to install"'

# ---------- normal mode on an EXISTING node (re-run; its unit runs as the owner) ----------
INST_UNIT_USER=pilnk run_install PILNK_NORMAL=1
ok "normal: exit 0"                        '[ $RC -eq 0 ]'
ok "normal: sources helper, calls hw_decide, hw_pin_readsb, hw_dashboard_port" 'for f in hw_decide hw_pin_readsb hw_dashboard_port; do calls | grep -q "^pilnk-hw-setup.sh $f$" || exit 1; done'
ok "normal: sudo systemctl restart pilnk"  'calls | grep -q "^sudo systemctl restart pilnk$"'
ok "normal: sudo systemctl enable pilnk"   'calls | grep -q "^sudo systemctl enable pilnk"'
ok "normal: bootstrap-selfheal.sh runs"    'calls | grep -q "^bootstrap-selfheal.sh"'
ok "normal: pilnkradio-install.sh without SKIP_CONFIG" 'calls | grep -q "^pilnkradio-install.sh SKIP_CONFIG= NONINTERACTIVE=1"'
ok "normal: readsb is not disabled"        '! calls | grep -q "systemctl disable"'
ok "normal: Ready-to-install prompt shown" 'printf "%s" "$TTYOUT" | grep -q "Ready to install"'

# ---------- M10: curl | bash fetches the helper with retries ----------
INST_NO_HELPER=1 INST_UNIT_USER=pilnk run_install PILNK_NORMAL=1
ok "M10: no helper beside install.sh -> fetched from GitHub, install exit 0" '[ $RC -eq 0 ] && calls | grep -q "^curl .*pilnk-hw-setup.sh"'
ok "M10: the helper fetch retries (--retry 3 --retry-delay 2), flags otherwise unchanged" \
   'calls | grep -qx "curl -fsSL --retry 3 --retry-delay 2 --max-time 20 https://raw.githubusercontent.com/slingb1ade/PiLNK/main/pilnk-hw-setup.sh -o .*"'
ok "M10: the stub helper was sourced (hw_decide ran)" 'calls | grep -q "^pilnk-hw-setup.sh hw_decide$"'

# ---------- Part B phase 2: a NEW install runs PiLNK as pilnk-svc ----------
SVCH="$ROOT/svchome"
INST_SWITCHED=1 run_install PILNK_NORMAL=1
SVCH="$ROOT/svchome"
ok "inst: new install exits 0"            '[ $RC -eq 0 ]'
ok "inst_creates_pilnk_svc"               'calls | grep -qx "sudo useradd --system --home-dir $SVCH --create-home --shell /usr/sbin/nologin pilnk-svc"'
ok "inst_groups_video_journal"            'calls | grep -qx "sudo usermod -aG video pilnk-svc" && calls | grep -qx "sudo usermod -aG systemd-journal pilnk-svc"'
ok "inst_no_plugdev_without_datalink"     '! calls | grep -q "usermod -aG plugdev"'
ok "inst_app_under_svc_home: cloned as pilnk-svc" 'calls | grep -q "^sudo -u pilnk-svc -H git clone -q https://github.com/slingb1ade/PiLNK.git $SVCH/pilnk$"'
ok "inst_app_under_svc_home: config.json there" '[ -s "$SVCH/pilnk/config.json" ] && [ ! -e "$HOME/pilnk/config.json" ]'
ok "inst_app_under_svc_home: unit User=pilnk-svc" 'grep -qx "User=pilnk-svc" "$ROOT/tee/pilnk.service" && grep -qx "WorkingDirectory=$SVCH/pilnk" "$ROOT/tee/pilnk.service" && grep -qx "ExecStart=/usr/bin/python3 $SVCH/pilnk/app.py" "$ROOT/tee/pilnk.service"'
ok "inst_sudoers_fixed_list_only: install.sh writes no sudoers of its own" '! calls | grep -q "pilnk-ota"'
ok "inst_sudoers_fixed_list_only: template is the fixed list, no daemon-reload, no ALL command" \
   '[ "$(grep -vc "^#" "$REPO/rootside/sudoers.template")" = 1 ] && ! grep -q daemon-reload "$REPO/rootside/sudoers.template" && ! grep -Eq "NOPASSWD: *ALL|ALL$" "$REPO/rootside/sudoers.template"'
ok "inst_root: unit written before root syncs (rootsync reads User= from it)" \
   'a=$(calls | grep -n "^sudo tee /etc/systemd/system/pilnk.service" | head -1 | cut -d: -f1); b=$(calls | grep -n "rootsync.sh --install-self$" | head -1 | cut -d: -f1); c=$(calls | grep -n "^sudo /usr/local/lib/pilnk/rootsync$" | head -1 | cut -d: -f1); [ -n "$a" ] && [ -n "$b" ] && [ -n "$c" ] && [ "$a" -lt "$b" ] && [ "$b" -lt "$c" ]'
ok "inst_root: install-self runs from the fresh clone" 'calls | grep -qx "sudo bash $SVCH/pilnk/rootsync.sh --install-self"'
ok "inst_root_switched_at_end: says so"   'printf "%s" "$TTYOUT" | grep -q "Root runs only signed PiLNK code"'
ok "inst_root_switched_at_end: engine built by root s own unit (root build dir, signed copy)" 'calls | grep -qx "sudo systemctl start pilnk-audio-build"'
ok "inst: never runs pilnkradio-install.sh by hand (no PILNK_ROOT_BUILD there)" '! calls | grep -q "pilnkradio-install.sh"'
ok "inst: no bootstrap-selfheal on a new install (rootsync owns root s files)" '! calls | grep -q "bootstrap-selfheal"'
ok "inst: engine never built from the user s tree" '! calls | grep -q "^pilnkradio-install.sh"'
ok "inst_owner_account_untouched"         '! calls | grep -E "^(sudo )?(usermod|gpasswd)" | grep -vq " pilnk-svc$"'
ok "inst: owner re-run hint names the PiLNK account" 'printf "%s" "$TTYOUT" | grep -q "sudo -u pilnk-svc"'

run_install PILNK_NORMAL=1
SVCH="$ROOT/svchome"
ok "inst not switched: still exit 0"      '[ $RC -eq 0 ]'
ok "inst not switched: warns it finishes on its own" 'printf "%s" "$TTYOUT" | grep -q "finish switching on its own"'
ok "inst not switched: no engine build from a missing copy" '! calls | grep -q "pilnk-audio-build"'

INST_SVC_EXISTS=1 INST_SWITCHED=1 INST_UNIT_USER=pilnk-svc run_install PILNK_NORMAL=1
ok "inst re-run on a pilnk-svc node: no second useradd" '[ $RC -eq 0 ] && ! calls | grep -q "useradd"'
ok "inst re-run on a pilnk-svc node: stays pilnk-svc" 'grep -qx "User=pilnk-svc" "$ROOT/tee/pilnk.service"'

INST_UNIT_USER=aj run_install PILNK_NORMAL=1
ok "inst_existing_node_unchanged: no pilnk-svc created" '[ $RC -eq 0 ] && ! calls | grep -Eq "useradd|usermod"'
ok "inst_existing_node_unchanged: app stays in the owner s home" '[ -s "$HOME/pilnk/config.json" ] && grep -qx "User=pilnk" "$ROOT/tee/pilnk.service"'
ok "inst_existing_node_unchanged: no inline root sync" '! calls | grep -q rootsync'

# ---------- update.sh ----------
# run_update VERSION_BEFORE VERSION_AFTER [env...]; sets RC.
run_update() {
  local before="$1" after="$2"; shift 2
  mkroot
  export HOME="$ROOT/home"; P="$HOME/pilnk"; mkdir -p "$P"
  echo "$before" > "$P/VERSION"; echo "$after" > "$ROOT/.newver"
  printf 'from whisper_atc import x\n' > "$P/app.py"
  printf '#!/bin/bash\n' > "$P/bootstrap-selfheal.sh"
  printf '#!/bin/bash\n' > "$P/pilnkradio-install.sh"
  fakebin bash 'exec /bin/bash "$@"'   # log bash invocations (bootstrap-selfheal.sh)
  fakebin git 'case "$1" in reset) cp "$ROOT/.newver" VERSION;; esac'
  fakebin sudo ''
  fakebin sleep ''
  env "$@" bash "$REPO/update.sh" >/dev/null 2>&1; RC=$?
}
run_update 1.0.0 1.0.1 PILNK_UPDATE_NO_RESTART=1
ok "no-restart: exit 0 on update"          '[ $RC -eq 0 ]'
ok "no-restart: fetch and reset still run" 'calls | grep -q "^git fetch origin main" && calls | grep -q "^git reset --hard origin/main"'
ok "no-restart: whisper guard still runs"  '! grep -q "^from whisper_atc" "$P/app.py"'
ok "no-restart: no restart of pilnk"       '! calls | grep -q "systemctl restart pilnk"'
ok "no-restart: no self-heal bootstrap"    '! calls | grep -q "bootstrap-selfheal"'
ok "no-restart: no audio build trigger"    '! calls | grep -q "pilnk-audio-build"'
run_update 1.0.0 1.0.0 PILNK_UPDATE_NO_RESTART=1
ok "no-restart: exit 0 when VERSION unchanged" '[ $RC -eq 0 ]'
ok "no-restart: unchanged still no restart" '! calls | grep -q "systemctl restart pilnk"'
run_update 1.0.0 1.0.1 PILNK_X=1
ok "default: self-heal bootstrap runs"     'calls | grep -q "bootstrap-selfheal"'
ok "default: audio build triggered"        'calls | grep -q "systemctl start --no-block pilnk-audio-build"'
ok "default: sudo -n systemctl restart pilnk" 'calls | grep -q "^sudo -n systemctl restart pilnk$"'
run_update 1.0.0 1.0.0 PILNK_X=1
ok "default: unchanged VERSION still exits 3" '[ $RC -eq 3 ]'
ok "default: unchanged VERSION still no restart" '! calls | grep -q "systemctl restart pilnk"'

# ---------- pilnkradio-install.sh PILNKRADIO_SKIP_CONFIG ----------
# CONFIG_ONLY skips the compile; the engine side is faked.
run_radio() {
  mkroot
  export HOME="$ROOT/home"; mkdir -p "$HOME/pilnk" "$ROOT/tee"
  fakebin sudo 'case "$1" in tee) cat > "$ROOT/tee/$(basename "${@: -1}")";; esac'
  fakebin curl 'exit 0'; fakebin journalctl ''; fakebin udevadm ''; fakebin hostname 'echo testpi'
  env PILNKRADIO_STATE_FILE="$ROOT/state.json" PILNKRADIO_NONINTERACTIVE=1 PILNKRADIO_CONFIG_ONLY=1 \
      PILNKRADIO_SERIAL=00000042 "$@" bash "$REPO/pilnkradio-install.sh" >/dev/null 2>&1; RC=$?
}
run_radio
ok "radio control: config.json written without the flag" '[ $RC -eq 0 ] && [ -s "$ROOT/tee/config.json" ]'
ok "radio CONFIG_ONLY: udev rule installed + reloaded" 'calls | grep -q "^sudo cp .*99-pilnk-v4.rules /etc/udev/rules.d/" && calls | grep -q "^sudo udevadm control --reload"'
run_radio PILNKRADIO_SKIP_CONFIG=1
ok "radio SKIP_CONFIG: exit 0"             '[ $RC -eq 0 ]'
ok "radio SKIP_CONFIG: no config.json written" '[ ! -e "$ROOT/tee/config.json" ] && ! calls | grep -q "mkdir -p /etc/pilnkradio"'
ok "radio SKIP_CONFIG: engine not enabled/started" '! calls | grep -Eq "systemctl (enable|restart|start) pilnkradio"'
ok "radio SKIP_CONFIG: no udev wake rule copied" '! calls | grep -q "99-pilnk-v4.rules"'
ok "radio SKIP_CONFIG: udev not reloaded" '! calls | grep -q "udevadm control"'
ok "radio SKIP_CONFIG: unit still copied + daemon-reload" 'calls | grep -q "^sudo cp .*pilnkradio.service /etc/systemd/system/" && calls | grep -q "systemctl daemon-reload"'

# ---------- the Pi 5 must be able to run the build ----------
ok "pilnkradio/CMakeLists.txt has no -march/-mcpu/-mtune" '! grep -Eq -- "-m(arch|cpu|tune)" "$REPO/pilnkradio/CMakeLists.txt"'
