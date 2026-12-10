#compdef sfl superfluid
# Superfluid tab completion for zsh.
# Add to ~/.zshrc, after compinit:   eval "$(sfl completions zsh)"

_sfl_steps() {
  local -a lines steps
  lines=("${(@f)$(${words[1]} __complete steps 2>/dev/null)}")
  [[ -n ${lines[1]} ]] || return 1
  steps=("${(@)lines/$'\t'/:}")
  _describe -V -t steps 'step' steps
}

_sfl() {
  local prog=${words[1]}
  local -a lines verbs
  if (( CURRENT == 2 )); then
    lines=("${(@f)$($prog __complete verbs --describe 2>/dev/null)}")
    verbs=("${(@)lines/$'\t'/:}")
    _describe -t commands 'command' verbs
    return
  fi
  case ${words[CURRENT-1]} in
    --before|--after) _sfl_steps; return ;;
    --id) compadd -- ${(f)"$($prog __complete ids 2>/dev/null)"}; return ;;
  esac
  case ${words[2]} in
    retry|again|skip|replace|fix|edit|rerun|invalidate|log)
      if (( CURRENT == 3 )) && [[ ${words[CURRENT]} != -* ]]; then _sfl_steps; return; fi ;;
    completions) compadd bash zsh fish; return ;;
    help) compadd all ${(f)"$($prog __complete verbs 2>/dev/null)"}; return ;;
  esac
  compadd -- ${(f)"$($prog __complete flags ${words[2]} 2>/dev/null)"}
}

# Installed as an autoloaded _sfl file (e.g. by Homebrew): complete now.
# Sourced or eval'ed from ~/.zshrc: register the completion.
if [[ ${zsh_eval_context[-1]} == loadautofunc ]]; then
  _sfl "$@"
else
  compdef _sfl sfl superfluid
fi
