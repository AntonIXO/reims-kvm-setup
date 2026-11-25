# Shared launcher helpers; source from a Bash launcher.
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
