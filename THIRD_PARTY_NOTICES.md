# Third-party software

Cosmostro's own code is under the [Apache License 2.0](LICENSE). It runs alongside software by
other people, under their licenses. Names of projects and makers are used only to say what
Cosmostro works with; it is not affiliated with or endorsed by any of them.

## In the release bundles

`cosmostro-stack-N.tar.gz` is for 64-bit Arm (Raspberry Pi), `cosmostro-stack-N-amd64.tar.gz` for
64-bit Intel and AMD.

Compiled by us from these releases (`sources` in [`cosmostro/downloads.yaml`](cosmostro/downloads.yaml)), with the changes in [`patches/`](patches/README.md):

| Software | Authors | License |
|---|---|---|
| [INDI](https://github.com/indilib/indi) | Jasem Mutlaq and contributors | Mostly LGPL-2.1-or-later; some parts GPL-2.0-or-later or BSD |
| [indi-asi, indi-qhy, indi-playerone, indi-svbony and indi-toupbase](https://github.com/indilib/indi-3rdparty) camera drivers | Jasem Mutlaq and contributors | LGPL-2.1-or-later |
| indi-gphoto, the DSLR driver, from the same repository | Jasem Mutlaq, Geoffrey Hausheer and contributors | GPL-2.0-or-later, with LGPL parts |
| indi-eqmod, for Sky-Watcher and EQMod mounts, from the same repository | Geehalel, Jasem Mutlaq and contributors | GPL-3.0-or-later |
| [PHD2](https://github.com/OpenPHDGuiding/phd2) | Craig Stark, the Open PHD Guiding team and contributors | BSD-3-Clause, plus the parts it bundles |

The license texts are in the bundle, installed to `/usr/share/doc/cosmostro-stack/licences/`. The
exact source, with our changes applied, is published beside each bundle, as
`cosmostro-stack-N-source.tar.gz` and `cosmostro-stack-N-amd64-source.tar.gz`. Our patches carry the license of the project each one changes.

## Not distributed by us

| Software | Where the appliance gets it |
|---|---|
| Raspberry Pi OS and Debian packages, among them libgphoto2 and LibRaw | Raspberry Pi's and Debian's servers |
| [ASTAP](https://www.hnsky.org/astap.htm) plate solver by Han Kleijn (MPL-2.0) and its star databases | SourceForge, only when you press the button. The databases are made from ESA Gaia data (ESA/Gaia/DPAC) |
| [Tailscale](https://github.com/tailscale/tailscale) (BSD-3-Clause), installed but off | Tailscale's package server. Using the service is under Tailscale's terms |
| ZWO camera libraries and udev rules | The INDI 3rd-party repository, only when you press the button. ZWO's license |
| QHY camera library and firmware | The same, only when you press the button. QHY's own closed software |
| Player One, SVBONY and ToupTek camera libraries | The same, only when you press the button. Each maker's own closed software |

## Trademarks

Raspberry Pi is a trademark of Raspberry Pi Ltd. ASCOM and Alpaca, ZWO, QHY, Player One, SVBONY,
ToupTek, Canon, Celestron, Sky-Watcher, Tailscale and the other names here belong to their owners.

The Cosmostro logo was made with an AI image tool.

The alignment star positions in `cosmostro/stars.py` are from the
[HYG database](https://github.com/astronexus/HYG-Database), CC BY-SA 4.0.
