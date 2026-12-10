# Superfluid tab completion for bash.
# Add to ~/.bashrc:   eval "$(sfl completions bash)"

_sfl() {
    local prog cur prev verb
    prog="${COMP_WORDS[0]}"
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"
    COMPREPLY=()
    if [ "$COMP_CWORD" -eq 1 ]; then
        COMPREPLY=( $(compgen -W "$("$prog" __complete verbs 2>/dev/null)" -- "$cur") )
        return 0
    fi
    verb="${COMP_WORDS[1]}"
    case "$prev" in
        --before|--after)
            COMPREPLY=( $(compgen -W "$("$prog" __complete steps 2>/dev/null | cut -f1)" -- "$cur") )
            return 0 ;;
        --id)
            COMPREPLY=( $(compgen -W "$("$prog" __complete ids 2>/dev/null)" -- "$cur") )
            return 0 ;;
    esac
    case "$verb" in
        retry|again|skip|replace|fix|edit|rerun|invalidate|log)
            if [ "$COMP_CWORD" -eq 2 ] && [[ "$cur" != -* ]]; then
                COMPREPLY=( $(compgen -W "$("$prog" __complete steps 2>/dev/null | cut -f1)" -- "$cur") )
                return 0
            fi ;;
        completions)
            COMPREPLY=( $(compgen -W "bash zsh fish" -- "$cur") )
            return 0 ;;
        help)
            COMPREPLY=( $(compgen -W "all $("$prog" __complete verbs 2>/dev/null)" -- "$cur") )
            return 0 ;;
    esac
    if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "$("$prog" __complete flags "$verb" 2>/dev/null)" -- "$cur") )
    fi
    return 0
}
complete -F _sfl sfl superfluid
