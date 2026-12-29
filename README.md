# Rocketman

A home seismograph for two home-built sensors and a Raspberry Pi. It records around the clock, shows the ground moving live in a browser, checks the world's earthquakes and nuclear tests against its own recordings, and can put a view-only version on a public website.

**See it running:** [seismo.rocketman55.net](https://seismo.rocketman55.net), near Albuquerque, New Mexico. Its home page is [rocketman55.net](https://rocketman55.net).

**Want to run it yourself?** Follow the **[instruction manual](docs/MANUAL.md)**, step by step from an empty SD card to a working seismograph. The [hardware page](docs/HARDWARE.md) shows what we built.

![Live traces of both sensors, with frequency bands, a map and a list of world events](docs/traces.png)

*All pictures here show the built-in demo, with simulated data.*

## What it does

- **Live traces** of a vertical and a horizontal sensor, with frequency bands underneath.
- **Paper drum**, a whole day on one sheet, like the classic instruments.
- **Quake matching** that measures instead of guessing (see below).
- **Save this** keeps a stretch of recording as its own event, with room for a write-up.
- **Local noise** such as footsteps, doors and traffic is shaded on the home screen, and can be dimmed.
- **Public website** with the live graph and the captures you choose to show.
- **Phone alerts** when a quake is detected, free, through the website's Home Screen icon or the ntfy app.
- **Standard files.** Recordings are miniSEED day files that other seismology software can open.

| Paper drum | Map |
|---|---|
| ![A day of both sensors drawn as paper drums](docs/paper-drum.png) | ![Map with fault lines, plate boundaries and a detected quake](docs/map.png) |

## Try it without any sensors

```
python3 -m venv .venv
. .venv/bin/activate
pip install numpy pyserial cryptography
python3 app/demo.py
```

Then open http://localhost:8080 for the home screen and http://localhost:8082 for the website.

## What you need for the real thing

- A Raspberry Pi 4B with 4 GB of memory, running Ubuntu 26.04.
- Two sensors that send plain whole numbers, one per line, at 9600 baud, each on a USB serial adapter.
- Optional: a USB drive for the recordings, and a second Pi (a 3B is enough) for the website.

**Our own hardware:** two home-built sensors, a long horizontal pendulum and a smaller vertical one, each with [Infiltec QM-1.0](https://www.infiltec.com/seismo/) electronics that send about 21 readings a second. [More about the hardware](docs/HARDWARE.md).

**Connecting your own?** The [instruction manual](docs/MANUAL.md) says what works, what is untested, and how to set it up step by step.

## Set it up

This is the short version, for a Pi that already runs Ubuntu. The [manual](docs/MANUAL.md#3-install-it-on-the-pi) starts from an empty card.

```
git clone https://github.com/MGeezy1/Rocketman
cd Rocketman
sudo bash seismo-setup.sh     # install the program, network time and automatic start
sudo seismo sensors           # find and test both sensors, then start recording
sudo seismo screen home       # let other computers at home open the screen
```

The setup never formats a drive and never deletes recordings. To update, run `git pull` in that folder, then `sudo bash seismo-setup.sh` again. Settings and recordings are kept.

| Command | What it does |
|---|---|
| `seismo check` | Shows whether everything is healthy |
| `seismo show` | Opens the screen, or shows its address |
| `sudo seismo drive` | Records to a USB drive that is already formatted |
| `sudo seismo flip` | Swaps which sensor is called vertical and horizontal |
| `sudo seismo screen private` | Lets only the Pi itself open the screen |
| `sudo seismo alert` | Sends alerts through the ntfy app, while no phone is connected |

The home screen has no password. It answers only your home network and your Tailscale devices.

## Put it on the web

![The public website's home page](docs/website.png)

With the website on a second Pi:

1. On the recorder: `sudo seismo publish WEBSITE-PI-ADDRESS`
2. On the website Pi: `sudo bash seismo-setup.sh website RECORDER-ADDRESS`
3. Point a web address at port 8081 of the website Pi. `tunnel-setup.sh` does this with a Cloudflare tunnel, if `cloudflared` is already installed.

With one Pi, run `sudo seismo publish` instead of steps 1 and 2.

**Never expose port 8080.** That is the home screen, where recordings can be saved and deleted.

The web addresses and the wording "Near Albuquerque, NM" are ours. For your own site, change them in `app/website.py`, `app/public.py`, `app/push.py` and `splash-source/`.

## How a detection is decided

1. The quake's place, depth and time, from the US Geological Survey, tell when each kind of wave is due.
2. The recording from the Albuquerque Seismological Laboratory (station IU.ANMO) shows whether the waves really came, and what they looked like.
3. Those waves are compared with our own recording at that moment, and at every other moment of the day before.
4. A quake counts as detected only if chance would do as well at most 1 time in 200.

Shaking at the right moment is never enough, because a truck can do that too.

We tried this with a professional New Mexico station in place of ours, on 796 quakes that played no part in the design. It found 106 of the 220 that Albuquerque recorded clearly. At random moments it raised a false alarm about 1 time in 170. Home-built sensors are noisier, so they will find fewer.

## Privacy

- The station's position stays on the recorder. The website shows no position, and no distances from the station or arrival times, because a few of those together would give it away.
- Local noise shading never leaves the home screen, because it would show when somebody is home.
- Saved events stay private until you choose to show them on the website.
- Alert keys live in `/var/lib/seismograph-keys` on the recorder. Don't copy that folder anywhere.

## What is where

| Path | Contents |
|---|---|
| `app/seismograph.py`, `recorder.py`, `signals.py` | Home screen server, recording, filters |
| `app/world.py`, `station.py`, `local.py` | World events, matching, local noise |
| `app/public.py`, `website.py` | The view-only data and the website |
| `app/alert.py`, `push.py` | Phone alerts |
| `app/web/` | The pages and map data |
| `splash-source/` | The Rocket Man home page and its rocket launches page. Edit `page.html` or `launches-page.html`, run `python3 build.py` in that folder, then move the new `splash.html` and `launches.html` to `app/web/` |
| `docs/` | The instruction manual, the hardware page and pictures |
| `tests/` | `python3 tests/test_all.py` (also needs obspy) and `bash tests/test_setup.sh` |

## Credits

Sensor electronics (QM-1.0): [Infiltec](https://www.infiltec.com/seismo/). Earthquakes, faults and plate boundaries: US Geological Survey. Albuquerque's recordings: NSF SAGE (EarthScope). Map outlines: Natural Earth. Space data: The Space Devs, CelesTrak and Open-Meteo. Stars: Hipparcos catalog via d3-celestial. The Rocket Man drawing: Melissa, 2004.
