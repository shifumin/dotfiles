-- Prefix: ctrl+t (carried over from tmux).

-- Pass the prefix key itself through to programs (e.g. fzf's ctrl+t).
rex.bind("ctrl+t>t", "pane.send_key", { key = "ctrl+t" })

-- Sessions
rex.bind("ctrl+t>shift+n", "session.next")
rex.bind("ctrl+t>shift+p", "session.previous")
rex.bind("ctrl+t>ctrl+q", "session.close")

-- Panes
-- Back to the pane used before this one (tmux: last-pane || last-window).
rex.bind("ctrl+t>ctrl+t", "client.navigate.back")
-- Close the pane, else the tab (tmux: kill-pane || kill-window).
rex.bind("ctrl+t>ctrl+x", "client.close")
