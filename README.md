# OptiArk New
The new repo for building OptiArk packs, all old versions that are not 1.21.11 are now depricated and will NOT be updated unless some surious issue pops up with the packs.

# 26.1 Notes:
I will be updating the pack as soon as some other mods like Vulkanmod get support, if that takes too long I will update the pack anyway.

# Extra Notes:
If you feel like a version should be supported for this pack, then use the update.sh command to make your own version of the pack, its super simple and usualy works very well, its reccomended the lowest you go is 1.21.4 for the version. The script also tells you what incompatible mods there are too.
#### Note: For ModpackUtils and MainMenuCredits, re enable those mods if their disabled as those are supported from 1.21-1.21.11 even though it says their not.

# Update.sh Usage
#### Discription: Lets you upgrade or downgrade modpacks and update/downgrade all of the mods with it.
#### Usage: ``./upgrade-pack.sh <pack-folder> <new-mc-version>``
#### Example: ``./upgrade-pack.sh sodium 1.21.10``

# update-mods.py Usage
#### Discription: Updates every mod in a pack to its newest version for the pack's MC version, then rolls mods back until they're all compatible (reads each jar's fabric.mod.json). Iris is always kept at its newest version and Sodium at the exact version Iris pins (or the oldest Sodium release if there's no pin). Sodium Extra etc. get rolled back to match.
#### Usage: ``./update-mods.py <pack-folder> [--dry-run] [--allow-beta] [--allow-alpha] [--keep-loader] [--disable-unresolved]``
#### Example: ``./update-mods.py nvidium --dry-run``

# build-all.sh Usage
#### Discription: Refreshes and exports every pack (or just the ones you name) as a Modrinth .mrpack into the out/ folder for test launching.
#### Usage: ``./build-all.sh [pack-folder...]``
#### Example: ``./build-all.sh`` or ``./build-all.sh sodium nvidium``

# disable-mod.sh Usage
#### Discription: Lets you disable mods in any of the 3 packs
#### Usage: ``./disable-mod.sh sodium nvidium``

# Tools used:
- PackWiz
- Sodium
- Vulkanmod (Only Used in Vulkanmod pack)
- Not Enough Vulkan (Only Used in Vulkanmod pack)
- Nvidium (Only Used in Nvidium pack)
- c2me
- Chunky
- Collective
- FabricAPI
- Fabric Language Kotlin
- Fancymenu
- Ferrite Core
- Iris Shaders
- Koncrete And Melody
- Krypton
- Lamb Dynamic Lights
- Lithium
- Main Menu Credits
- ModMenu
- Ore Harvester (Does not work right now for an unknown reason)
- Placeholder API
- Sodium Extra
- Tree Harvester (Does not work right now for an unknown reason)
- Very Many Players
- WI Zoom
- YACL (Yet Another Config Lib)
- Apple Skin (coming later)
### Huge thanks to all of the creators of these mods for making this pack possible.
