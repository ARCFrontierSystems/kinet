# Superfluid tab completion for fish.
# Save as ~/.config/fish/completions/sfl.fish
# (and as superfluid.fish to complete the long command name too).

function __sfl_verbs
    command sfl __complete verbs --describe 2>/dev/null
end

function __sfl_steps
    command sfl __complete steps 2>/dev/null
end

function __sfl_ids
    command sfl __complete ids 2>/dev/null
end

for prog in sfl superfluid
    complete -c $prog -f
    complete -c $prog -n __fish_use_subcommand -a '(__sfl_verbs)'
    complete -c $prog -n '__fish_seen_subcommand_from retry again skip replace fix edit rerun invalidate log' -a '(__sfl_steps)'
    complete -c $prog -n '__fish_seen_subcommand_from insert add' -l before -x -a '(__sfl_steps)' -d 'insert before step N'
    complete -c $prog -n '__fish_seen_subcommand_from insert add' -l after -x -a '(__sfl_steps)' -d 'insert after step N'
    complete -c $prog -n '__fish_seen_subcommand_from completions' -a 'bash zsh fish'
    complete -c $prog -n '__fish_seen_subcommand_from help' -a 'all (__sfl_verbs)'
    complete -c $prog -l id -x -a '(__sfl_ids)' -d 'act on this workflow'
    complete -c $prog -l json -d 'print exactly one JSON object'
    complete -c $prog -l yes -d 'accept warnings and confirmations'
    complete -c $prog -n '__fish_seen_subcommand_from run start continue resume go retry again skip replace fix edit insert add' -l notify -d 'desktop notification when it stops'
    complete -c $prog -n '__fish_seen_subcommand_from run start continue resume go retry again skip replace fix edit insert add' -l stall -x -d 'stop after this long with no output'
    complete -c $prog -n '__fish_seen_subcommand_from run start continue resume go retry again skip replace fix edit insert add' -l timeout -x -d 'stop after this long in total'
    complete -c $prog -n '__fish_seen_subcommand_from run start' -s s -l step -x -d 'add one step'
    complete -c $prog -n '__fish_seen_subcommand_from run start' -s o -l once -x -d 'add a run-once step'
    complete -c $prog -n '__fish_seen_subcommand_from run start' -l detach -d 'run in the background'
    complete -c $prog -n '__fish_seen_subcommand_from run start rerun undo replace fix edit insert add skip retry again clean' -l dry-run -d 'show without doing it'
    complete -c $prog -n '__fish_seen_subcommand_from replace fix edit insert add skip retry again' -l no-run -d 'make the change but do not continue'
    complete -c $prog -n '__fish_seen_subcommand_from history ls' -l stats -d 'add totals of time not rerun'
end
