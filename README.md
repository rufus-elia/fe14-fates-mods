# Fire Emblem Fates Special Edition (EUR) — Azahar mods + live editor

Gameplay patch and a live in-game editor for **Fire Emblem Fates Special Edition, European release** on the **Azahar** 3DS emulator (Windows).

> **Only the European Special Edition is supported** (title ID `000400000017A800`, product code `CTR-P-BFZP`, no update installed).
> Other versions (Birthright/Conquest cartridges, USA, Japan, or the game with an update) have different code; this patch does nothing useful there and may crash them.
> No game files are included — you need your own legally dumped copy.

## What's in it

### Gameplay patch (`code.ips`)
| Change | Details |
|---|---|
| **+10 to every stat on level-up** | Flat +10 to every stat for your units, instead of the random growth roll (each stat's bonus can be set separately, 0–255). Never goes past a cap. Enemies and other armies level up normally. |
| **Stat caps of 200** | Str, Mag, Skl, Spd, Lck, Def and Res cap at 200 for your units (each stat's cap can be set separately, 1–223). HP keeps its normal cap (the game stores current HP in a way that can't go above 127). Enemy caps are unchanged. |
| **EXP ×10** | Still at most one level per action, and no EXP at max level (game rules). |
| **Weapon rank EXP ×10** | Only for weapon EXP earned in battle (and the castle); new recruits keep their normal starting ranks. Still stops at the class's rank limit. |
| **Support points ×10** | The game's own +1 runs ten times, so supports still unlock one conversation at a time. |
| **Personal weapons for everyone** | Corrin's Yato (all forms) and Ganglari, Ryoma's Raijinto, Xander's Siegfried, Takumi's Fujin Yumi, Leo's Brynhildr and Ophelia's Missiletainn can be used by anyone whose class uses that weapon kind (Katana and Sword share a rank). The weapon rank and kind rules stay, and carry bonuses / effects work for the new user too. Each owner can be switched separately. The in-game description still says "Ryoma only" etc. |
| **Live editor link** | Lets the editor change the running game (see below). Does nothing on its own. |

Damage, items, classes and everything else are unchanged. All of this is the default; with the editor's **Mod** tab you can switch each change on or off and pick your own numbers.

With stats far above the normal caps, the battle forecast shows damage as 99 at most. That's only the display: the real hit does the full damage.

### Live editor (`FE14 Live Editor`)
A small program that runs next to Azahar and opens an editor page in your browser:
- **Units:** stats, level, EXP and current HP, kept within the game's limits (caps incl. Corrin's boon/bane and children's inherited caps, class max level incl. Eternal Seals, EXP 0–99).
- **Items:** add, replace, remove and refill the 5 item slots, and forge weapons +0 to +7 (the smithy's limit; only weapons the smithy can forge, with the game's own Mt / Hit / Crit bonuses). Equipped items and forged weapons are locked; enemy-only weapons aren't offered, and personal weapons only when the patch opens them up.
- **Convoy:** set how many copies are in each stack (up to 250), add new items (they stack like the game does), remove stacks, forge weapon stacks.
- **Gold:** 0–999,999.
- **My Castle:** foods (Beans, Meat, Fish…) and ores (Crystal, Pearl, Amber…), 0–99 each, the game's own maximum.
- **Mod settings:** switch each patch feature on or off and set the numbers (a separate level-up bonus for each stat, EXP / weapon EXP / support multipliers, a separate cap for each stat and which stats use it, whose personal weapons are open to everyone, editor link). Saving writes `code.ips` into Azahar's mods folder (the previous file is kept as `code.ips.bak`); restart the game to apply.
- **Right-stick refresh:** put the cursor on one of your units that has already acted and click the right stick (or press **F1**). That unit, and its pair-up partner, can act again, like Azura's Sing.

Only your own units can be edited. Every change is read back from the game, so the editor tells you if something didn't apply. Nothing is written to your save until you save in the game.

**Why the editor link:** Azahar's RPC server only writes to some parts of the game's memory, and Fates keeps its units outside them. With the link on, the editor leaves each change in a small mailbox the game can see, and the game copies it in on the next frame. Without the patch, the editor can only look.

## Requirements
- Windows with [Azahar](https://azahar-emu.org/) (tested with 2127.0.1)
- Fire Emblem Fates Special Edition, **European** version, no update installed
- For the editor: [Python 3](https://www.python.org/downloads/) (3.12 tested), no extra packages needed

## Install

### Patch
1. Download the latest zip from **Releases** and extract it.
2. Copy the `load` folder into your Azahar user folder (`%APPDATA%\Azahar`) so the file ends up at
   `%APPDATA%\Azahar\load\mods\000400000017A800\exefs\code.ips`.
3. Start (or restart) the game.

To turn the patch off, rename or remove `code.ips`. Your save keeps working either way; with the patch off, stats above the normal caps are capped again until it's back on.

### Editor
1. In Azahar's settings, open the **Debug** section and enable **RPC server**.
2. Copy the `FE14 Live Editor` folder anywhere.
3. With the game running (patch installed), double-click **`Start FE14 Editor.bat`**. Your browser opens the editor at `http://127.0.0.1:8814/`; keep the console window open while you use it.
4. Tick **Allow editing** to make changes (editing is off by default).

Right-stick refresh with controllers Windows doesn't treat as Xbox pads: click **Learn button** in the editor, then press the right stick once.

**Back up your save before editing.** The save folder is
`%APPDATA%\Azahar\sdmc\Nintendo 3DS\…\title\00040000\0017a800`.

## Notes
- Changes need the game to be running (not paused in Azahar) so it can pick them up.
- The editor only listens on your own PC (`127.0.0.1`). Azahar's RPC server itself has no password, so other devices on your network could also reach Azahar while it's on.
- Units from other players' castles reject very high stats; these mods are meant for single-player.

## License
MIT — see [LICENSE](LICENSE). Fire Emblem is a trademark of Nintendo / Intelligent Systems; this project is not affiliated with them.
