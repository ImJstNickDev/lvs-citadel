# lvs-installer

Cross-platform (Linux, Windows, macOS) tool that flashes an LVS OS image onto a tablet over
USB. Not implemented yet — see [../docs/design.md](../docs/design.md#9-images-and-installer).

```
lvs-installer --citadel https://citadel.example.com --license 0001 --token …   # online
lvs-installer --base base-1.0.lvsimg --device 0001.lvsimg                       # offline
```
