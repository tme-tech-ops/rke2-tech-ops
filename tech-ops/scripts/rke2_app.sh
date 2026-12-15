#!/bin/sh
# create for install_app (standalone): runs ~/rke2_installer.sh for the Install
# Task, with the deployment's settings in the environment.
#
# The installer gets each argument whole: the join token and the registry
# password are never part of a command string, so they aren't logged, stored
# in a runtime property, split at spaces or expanded.
#
# A reinstall during an update ("Run automatic reinstall" or a reinstall list)
# and Heal run this again. The installer converges: with nothing changed it
# changes nothing. The uninstall task runs only in the install workflow, so a
# reinstall or Heal doesn't uninstall RKE2 again.
set -u
# The fabric plugin leaves the settings in an env file on the VM. It holds passwords.
rm -f "$(dirname "$0")/env-$(basename "$0")"

log() { ctx logger info "$1"; }
fail() { ctx logger error "$1"; exit 1; }
# An optional input cleared in the form can arrive as None.
value() { [ "${1:-}" = "None" ] && return 0; printf '%s' "${1:-}"; }
# at_least <version> <minimum>: true when the dotted version is at least the minimum.
at_least() {
    [ -n "$1" ] && [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n 1)" = "$2" ]
}

# held <name>: what the offline package says it holds (rke2-save-version.txt).
held() { sed -n "s/^# $1: //p" ~/rke2-save-version.txt 2>/dev/null | head -n 1; }
# compare <name in the package's list> <version in the form>: notes a difference in $wrong.
wrong=""
compare() {
    have="$(held "$1")"
    want="$(value "$2")"
    [ -z "$have" ] || [ -z "$want" ] || [ "$have" = "$want" ] \
        || wrong="${wrong}${wrong:+; }$1: the package has ${have}, the form says ${want}"
}

workflow="$(ctx workflow-id 2>/dev/null || echo unknown)"
task="$(value "${RUN_ARG:-install}")"
[ -n "$task" ] || task=install
tls_san="$(value "${TLS_SAN:-}")"
reg_url="$(value "${REG_URL:-}")"
reg_user="$(value "${REG_USER:-}")"
reg_pass="$(value "${REG_PASS:-}")"
join_mode="$(value "${JOIN_MODE:-}")"
join_server="$(value "${JOIN_SERVER:-}")"
join_token="$(value "${JOIN_TOKEN:-}")"
offline_mode=$(printf '%s' "${OFFLINE_MODE:-false}" | tr '[:upper:]' '[:lower:]')
# They reach the installer as arguments only, so its environment holds no copy.
unset RUN_ARG TLS_SAN REG_URL REG_USER REG_PASS JOIN_MODE JOIN_SERVER JOIN_TOKEN OFFLINE_MODE
# The installer env_precheck put in the home directory, and its version.
installer=$(sed -n 's/^SCRIPT_VERSION=//p' ~/rke2_installer.sh 2>/dev/null | tr -d '"' | head -n 1)

case "$task" in
    install) set -- install ;;
    "install push") set -- install push ;;
    "install velero") set -- install velero ;;
    "install monitoring") set -- install monitoring ;;
    save) set -- save ;;
    push) set -- push ;;
    uninstall)
        if [ "$workflow" != "install" ]; then
            log "Install Task 'uninstall' runs only when the deployment is installed: nothing to do (${workflow} workflow)."
            exit 0
        fi
        set -- uninstall
        ;;
    join)
        case "$join_mode" in
            server|agent) ;;
            *) fail "Install Task 'join' needs Join Mode server or agent." ;;
        esac
        [ -n "$join_server" ] || fail "Install Task 'join' needs Join Server."
        [ -n "$join_token" ] || fail "Install Task 'join' needs Join Token."
        set -- join "$join_mode" "$join_server" "$join_token"
        ;;
    *) fail "Unknown Install Task '${task}'." ;;
esac
shown="$task"
[ "$task" = join ] && shown="join ${join_mode} ${join_server} ****"

# -tls-san: the installer takes it with install and join server only.
if [ -n "$tls_san" ]; then
    case "$task" in
        install|"install push") set -- "$@" -tls-san "$tls_san"; shown="${shown} -tls-san ${tls_san}" ;;
        join)
            if [ "$join_mode" = server ]; then
                set -- "$@" -tls-san "$tls_san"; shown="${shown} -tls-san ${tls_san}"
            else
                log "An agent doesn't use TLS SAN: it is ignored."
            fi
            ;;
        *) log "Install Task '${task}' doesn't use TLS SAN: it is ignored." ;;
    esac
fi

# -registry: install and join pull through it, push and install push push to
# it. The installer refuses it with uninstall and save, and install velero and
# install monitoring don't read it.
case "$task" in
    install|"install push"|push|join)
        if [ -n "$reg_url" ]; then
            [ -n "$reg_user" ] && [ -n "$reg_pass" ] \
                || fail "Registry URL is set, but the Registry Authentication Secret gave no username or password."
            # Installer v1.3.2 and later pass the password whole; a newline would still
            # break registries.yaml. v1.3.1 and older (such as an airgapped package saved
            # with them) write it into registries.yaml unescaped and pass it to the image
            # push unquoted, so these would change it.
            if at_least "$installer" 1.3.2; then
                case "$reg_pass" in
                    *[[:cntrl:]]*)
                        fail "The registry password has a control character, such as a newline, which registries.yaml can't hold. Use a registry password without one." ;;
                esac
            else
                case "$reg_pass" in
                    *[\"\\[:space:]*?[]*)
                        fail "The registry password has a double quote, a backslash, a space or tab, or *, ? or [, which installer ${installer:-(unknown version)} can't pass to the registry. Installer v1.3.2 and later take them: save a new airgapped package, or use a registry password without them." ;;
                esac
            fi
            set -- "$@" -registry "$reg_url" "$reg_user" "$reg_pass"
            shown="${shown} -registry ${reg_url} ${reg_user} ****"
        fi
        ;;
    *)
        [ -n "$reg_url" ] && log "Install Task '${task}' doesn't use the registry: Registry URL is ignored."
        ;;
esac
pushes=false
case "$task" in
    push|"install push")
        pushes=true
        [ -n "$reg_url" ] || fail "Install Task '${task}' needs Registry URL and the Registry Authentication Secret."
        ;;
esac

cd ~ || fail "No home directory."
[ -x ./rke2_installer.sh ] || fail "~/rke2_installer.sh is missing: env_precheck didn't put it there."
# An offline package holds one version of everything. Installers before v2.1.0 don't
# compare: they'd install the package's RKE2 whatever the form says, and stop half-way
# through an add-on.
if [ "$offline_mode" = "true" ]; then
    case "$task" in
        install|"install push"|push|join)
            compare "RKE2 Version" "${RKE2_VERSION:-}"
            ;;
        "install velero")
            compare "Velero Version" "${VELERO_VERSION:-}"
            compare "Velero AWS Plugin Version" "${VELERO_AWS_PLUGIN_VERSION:-}"
            ;;
        "install monitoring")
            compare "Prometheus Stack Version" "${KUBE_PROMETHEUS_STACK_VERSION:-}"
            compare "Fluent Bit Chart Version" "${FLUENT_BIT_CHART_VERSION:-}"
            compare "Fluent Bit Version" "${FLUENT_BIT_VERSION:-}"
            ;;
    esac
    [ -z "$wrong" ] || fail "The offline package holds other versions than the form. ${wrong}. Nothing was changed. Save a new package with these versions, or enter the package's versions in the form."
fi

# Airgapped, installer v2.1.0 pushes RKE2's own images first, and stops when the VM has
# no Docker: the Docker packages are in its second archive of images. So Docker is
# installed from that archive first. Older installers push that one first.
if [ "$offline_mode" = "true" ] && [ "$pushes" = "true" ] && at_least "$installer" 2.1.0 && ! command -v docker >/dev/null 2>&1; then
    images="$(ls -t rke2-install/rke2-utilities/container_images_*.tar.gz 2>/dev/null | head -n 1)"
    [ -n "$images" ] || fail "The VM has no Docker, which the push needs, and the offline package has no Docker packages. Save a new package."
    log "Installing Docker from the offline package: the push needs it."
    sudo ./rke2-install/rke2-utilities/image_pull_push.sh docker -f "$images" \
        || fail "Docker couldn't be installed from the offline package, and the push needs it."
fi

log "Running: rke2_installer.sh ${shown} (installer ${installer})"
sudo -E ./rke2_installer.sh "$@"
rc=$?
# Exit 1 isn't retried (non_recoverable_error_exit_codes): a retry would re-run
# the installer for a long time.
[ "$rc" -eq 0 ] || fail "rke2_installer.sh ${shown} failed with exit code ${rc}."
log "rke2_installer.sh ${shown} completed."
