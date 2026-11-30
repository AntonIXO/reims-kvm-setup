# Shared launcher helpers; source from a Bash launcher.
select_reims_installation() {
  local vm=$1 state=$1/reims selection=$1/reims/default-installation label saved actual
  primary_disk=$vm/mac_hdd_ng.img
  primary_vars=$state/OVMF_VARS.fd
  if [[ ! -e $selection && ! -L $selection ]]; then return 0; fi
  if [[ ! -f $selection || ! -r $selection ]]; then
    printf 'Cannot read the default macOS installation selection: %s\n' "$selection" >&2
    return 1
  fi
  label=$(<"$selection")
  if [[ ! $label =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$ ]]; then
    printf 'Invalid default macOS installation in %s\n' "$selection" >&2
    return 1
  fi
  primary_disk=$state/trial-$label-disk.qcow2
  primary_vars=$state/trial-$label-vars.fd
  saved=$state/trial-$label-base-stat
  if [[ ! -f $primary_disk || ! -f $primary_vars || ! -r $saved ]] ||
     ! actual=$(stat -c '%y|%s|%i' -- "$vm/mac_hdd_ng.img") || [[ $(<"$saved") != "$actual" ]]; then
    printf 'Default macOS installation %s is incomplete or its backing disk changed; refusing to boot a different disk.\n' "$label" >&2
    return 1
  fi
}

load_reims_osk() {
  local path=${REIMS_VM_APPLE_SMC_OSK_FILE:-$1/apple-smc-osk} LC_ALL=C
  reims_osk=${REIMS_VM_APPLE_SMC_OSK:-}
  if [[ -z $reims_osk && -r $path ]]; then
    IFS= read -r reims_osk < "$path" || :
  fi
  if [[ ! $reims_osk =~ ^[[:print:]]{64}$ || $reims_osk == *,* ]]; then
    printf 'AppleSMC requires a local 64-byte OSK without commas: %s (see REIMS.md).\n' "$path" >&2
    return 1
  fi
}
