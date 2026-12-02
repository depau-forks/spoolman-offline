# spoolman-offline

A Moonraker component that keeps Spoolman usable while the Spoolman server is down.

- The spool list is cached on disk (every 60 s while Spoolman is reachable).
- While it is not, spool reads through Moonraker's Spoolman proxy come from the
  cache, minus the usage not reported yet; names get an `[offline]` mark.
- The queue of unreported usage is saved to disk every 60 s, so it survives a
  restart or power cut (at most the last interval is lost).
- Reporting stays with Moonraker's own `[spoolman]` component, which sends the
  consumed length (`/use`), not an absolute weight.

Not supported: adding or editing spools while offline.

## Install

SSH into the printer and run, while nothing is printing. On a Creality printer:

```sh
git clone https://github.com/jigurdas/spoolman-offline.git /usr/data/spoolman-offline
sh /usr/data/spoolman-offline/install.sh
```

On RatOS and other Klipper hosts with `~/printer_data` and `~/moonraker`, as the
user that runs Moonraker:

```sh
git clone https://github.com/jigurdas/spoolman-offline.git ~/spoolman-offline
sh ~/spoolman-offline/install.sh
```

Other locations can be given with `CONFIG_DIR` and `MOONRAKER_DIR`.

A git checkout is also registered with Moonraker's update manager. Note that the
spool list shown by GuppyScreen is only re-read when the screen connects, a
spool is selected or **Reload** is pressed.

```ini
[spoolman_offline]
interval: 60
#data_dir: ~/printer_data/spoolman-offline
```

The component hooks internal Moonraker methods. If a Moonraker update changes
them, it disables itself with a warning and Spoolman works as before.

## Tests

    python3 -m unittest discover -s tests

## License

GPL-3.0-or-later, the same license family as Moonraker.
