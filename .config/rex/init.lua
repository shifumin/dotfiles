-- Migrated from tmux (~/.tmux.conf), Herdr and Ghostty. Prefix: ctrl+t.

-- Pass the prefix key itself through to programs.
rex.bind("ctrl+t>ctrl+t", "pane.send_key", { key = "ctrl+t" })

-- tmux
rex.bind("ctrl+t>shift+n", "session.next")
rex.bind("ctrl+t>shift+p", "session.previous")
rex.bind("ctrl+t>ctrl+q", "session.close")
