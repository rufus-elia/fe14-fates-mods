#!/usr/bin/env python3
"""FE14 Live Editor — Fire Emblem Fates Special Edition (EUR, 000400000017A800) on Azahar.

Talks to Azahar's RPC server (Emulation > Configure > Debug > "Enable RPC server")
on 127.0.0.1:45987 and serves an editor page on http://127.0.0.1:8814/.
Standard library only. Run:  python fe14_editor.py
"""
import argparse, json, os, random, socket, struct, sys, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TITLE_ID = 0x000400000017A800
GAME_NAME = 'Fire Emblem Fates Special Edition (EUR)'
# ---- addresses in this build (CTR-P-BFZP v2, no update; code.bin sha1 d62875c0...) ----
UNIT_PTR = 0x6DA0D8           # +0 -> unit pool (250 x 0x140, 1-based index), +4 -> forces (12 bytes each)
UNIT_SIZE, UNIT_COUNT = 0x140, 250
YOUR_FORCES = (0, 3, 4)       # on the map, reserve, fallen (casual) -- same as the patch
GAME_PTR = 0x6DA3E0           # -> game state; +0x38 gold (u32, max 999999)
GOLD_OFF, GOLD_MAX = 0x38, 999999
BOON_PTR = 0x6D3D30           # -> 0x40-byte entries used by Corrin's boon/bane (+0xb0) and child data (+0xb4)
JOBFLAG = 0x6D3B28            # +0x20 guard, +0x80 u64 "promoted" class flag mask; +0x28 guard, +0x2c special class (max Lv 101)
ETERNAL_STEP = 0x6D97C0 + 0xBC  # levels added per Eternal Seal (5)
CURSOR_PTR = 0x6D705C         # -> map cursor: float x +0x18, float y +0x1c
MAP_PTR = 0x6D7580            # -> map: +8 unit grid 32x32 (index = y<<5|x, value = pool index, 1-based)
CONVOY_PTR, CONVOY_SLOTS, CONVOY_MAX = 0x6D9780, 500, 250   # -> 500 x {u16 item, u16 flags, s32 count}
ACTED = 0x1                   # unit+8 status bit "has acted" (Sing clears it and the moved-distance byte +0x12d)
PAIR_LEAD, PAIR_CHILD = 0x2, 0x4    # unit+8 pair bits, partner pointer at unit+0xa8
STAT_NAMES = ['HP', 'Str', 'Mag', 'Skl', 'Spd', 'Lck', 'Def', 'Res']
# where each stat getter loads its gain byte ("ldrsb r1,[r5,#0xc8+i]" in the unmodded game)
GAIN_LOAD = {1: 0x52B3D4, 2: 0x52B090, 3: 0x52CE9C, 4: 0x52E460, 5: 0x52C7EC, 6: 0x52ABC8, 7: 0x52CAFC}
# My Castle resources (checked against the game: AddFood 0x457674 / AddOre 0x4579a0 clamp each count to 0..99 and set
# a "seen" bit; GetFood 0x54148c, GetOre 0x541524). Castle = *(*(*(0x6D1B30) + 8)) (own castle; +0xC is a visited one).
CASTLE_MGR = 0x6D1B30
CASTLE_MAX = 99
CASTLE_KINDS = {   # kind: (count array ptr, seen bits, game table with the count, names in the game's order)
    'food': (0xD8, 0xDE, 0x6D20B0, [('Meat', 'Strength', 'Nohr'), ('Milk', 'Speed', 'Nohr'), ('Cabbage', 'Resistance', 'Nohr'),
                                    ('Berries', 'Magic', 'Nohr'), ('Wheat', 'Defense', 'Nohr'), ('Beans', 'Strength', 'Hoshido'),
                                    ('Fish', 'Speed', 'Hoshido'), ('Daikon', 'Resistance', 'Hoshido'), ('Peaches', 'Magic', 'Hoshido'),
                                    ('Rice', 'Defense', 'Hoshido')]),
    'ore': (0xD4, 0xDC, 0x6D20E8, [('Crystal', 'swords', 'Nohr'), ('Ruby', 'lances', 'Nohr'), ('Sapphire', 'axes', 'Nohr'),
                                   ('Onyx', 'daggers', 'Nohr'), ('Emerald', 'bows', 'Nohr'), ('Topaz', 'tomes', 'Nohr'),
                                   ('Pearl', 'katana', 'Hoshido'), ('Coral', 'naginata', 'Hoshido'), ('Lapis', 'clubs', 'Hoshido'),
                                   ('Quartz', 'shuriken', 'Hoshido'), ('Jade', 'yumi', 'Hoshido'), ('Amber', 'scrolls', 'Hoshido')]),
}
WEAPON_RANKS = ['Sword', 'Lance', 'Axe', 'Dagger', 'Bow', 'Tome', 'Staff', 'Stone']
# Azahar's RPC server only performs writes inside these ranges (and still answers "ok" for the rest).
RPC_WRITABLE = ((0x00100000, 0x03F00000), (0x08000000, 0x10000000), (0x1E800000, 0x1EC00000))
# Everything else (Fates keeps its units elsewhere) goes through the patch's editor link: a mailbox in
# the unused tail of .bss that the game copies once per frame (+0 request, +4 ack, +8 count, +0xC records).
MAILBOX, MAILBOX_END = 0x77AD80, 0x77B000
LINK_MSG = ('Editing needs the editor link from the patch. Turn on "Live editor link" in the Mod tab, '
            'save, then restart the game.')

ITEMDB = json.loads(r'''{"items":[["None",20,0,0],["Bronze Sword",0,0,1],["Iron Sword",0,0,1],["Steel Sword",0,0,1],["Silver Sword",0,0,1],["Brave Sword",0,0,1],["Iron Kukri",0,0,0],["Steel Kukri",0,0,0],["Silver Kukri",0,0,0],["Armorslayer",0,0,1],["Wyrmslayer",0,0,1],["Killing Edge",0,0,1],["Levin Sword",0,0,1],["Ganglari",0,0,1],["Siegfried",0,0,0],["Bottle",0,0,1],["Umbrella",0,0,1],["Nohrian Blade",0,0,1],["Leo's Iceblade",0,0,1],["Selena's Blade",0,0,1],["Laslow's Blade",0,0,1],["Brass Katana",1,0,1],["Iron Katana",1,0,1],["Steel Katana",1,0,1],["Silver Katana",1,0,1],["Venge Katana",1,0,1],["Iron Katti",1,0,0],["Steel Katti",1,0,0],["Silver Katti",1,0,0],["Kodachi",1,0,1],["Wakizashi",1,0,1],["Axe Splitter",1,0,1],["Dual Katana",1,0,1],["Practice Katana",1,0,1],["Spirit Katana",1,0,1],["Hagakure Blade",1,0,1],["Yato",1,0,0],["Noble Yato",1,0,0],["Blazing Yato",1,0,0],["Grim Yato",1,0,0],["Shadow Yato",1,0,0],["Alpha Yato",1,0,0],["Omega Yato",1,0,0],["Raijinto",1,0,0],["Daikon Radish",1,0,1],["Parasol",1,0,1],["Raider Katana",1,0,1],["Sunrise Katana",1,0,1],["Takumi's Shinai",1,0,1],["Hana's Katana",1,0,1],["Hinata's Katana",1,0,1],["Bronze Lance",2,0,1],["Iron Lance",2,0,1],["Steel Lance",2,0,1],["Silver Lance",2,0,1],["Brave Lance",2,0,1],["Iron Javelin",2,0,0],["Steel Javelin",2,0,0],["Silver Javelin",2,0,0],["Javelin",2,0,1],["Spear",2,0,1],["Beast Killer",2,0,1],["Killer Lance",2,0,1],["Blessed Lance",2,0,1],["Broom",2,0,1],["Stick",2,0,1],["Hexlock Spear",2,0,1],["Xander's Lance",2,0,1],["Effie's Lance",2,0,1],["Peri's Lance",2,0,1],["Brass Naginata",3,0,1],["Iron Naginata",3,0,1],["Steel Naginata",3,0,1],["Silver Naginata",3,0,1],["Venge Naginata",3,0,1],["Iron Nageyari",3,0,0],["Steel Nageyari",3,0,0],["Silver Nageyari",3,0,0],["Swordcatcher",3,0,1],["Dual Naginata",3,0,1],["Guard Naginata",3,0,1],["Bolt Naginata",3,0,1],["Waterwheel",3,0,1],["Bamboo Pole",3,0,1],["Pine Branch",3,0,1],["Raider Naginata",3,0,1],["Bold Naginata",3,0,1],["Hinoka's Spear",3,0,1],["Subaki's Pike",3,0,1],["Oboro's Spear",3,0,1],["Bronze Axe",4,0,1],["Iron Axe",4,0,1],["Steel Axe",4,0,1],["Silver Axe",4,0,1],["Brave Axe",4,0,1],["Iron Star Axe",4,0,0],["Steel Star Axe",4,0,0],["Silver Star Axe",4,0,0],["Hand Axe",4,0,1],["Tomahawk",4,0,1],["Hammer",4,0,1],["Bolt Axe",4,0,1],["Killer Axe",4,0,1],["Aurgelmir",4,0,1],["Bölverk",4,0,0],["Frying Pan",4,0,1],["Bone Axe",4,0,1],["Raider Axe",4,0,1],["Berserker's Axe",4,0,1],["Camilla's Axe",4,0,1],["Arthur's Axe",4,0,1],["Beruka's Axe",4,0,1],["Brass Club",5,0,1],["Iron Club",5,0,1],["Steel Club",5,0,1],["Silver Club",5,0,1],["Venge Club",5,0,1],["Iron Mace",5,0,0],["Steel Mace",5,0,0],["Silver Mace",5,0,0],["Throwing Club",5,0,1],["Battering Club",5,0,1],["Pike-Ruin Club",5,0,1],["Dual Club",5,0,1],["Great Club",5,0,1],["Carp Streamer",5,0,1],["Hoe",5,0,1],["Adamant Club",5,0,1],["Rinkah's Club",5,0,1],["Ryoma's Club",5,0,1],["Fuga's Club",5,0,1],["Bronze Dagger",6,0,1],["Iron Dagger",6,0,1],["Steel Dagger",6,0,1],["Silver Dagger",6,0,1],["Soldier's Knife",6,0,1],["Fruit Knife",6,0,1],["Hunter's Knife",6,0,1],["Kris Knife",6,0,1],["Quill Pen",6,0,1],["Stale Bread",6,0,1],["Raider Knife",6,0,1],["Votive Candle",6,0,1],["Sacrificial Knife",6,0,1],["Felicia's Plate",6,0,1],["Jakob's Tray",6,0,1],["Brass Shuriken",7,0,1],["Iron Shuriken",7,0,1],["Steel Shuriken",7,0,1],["Silver Shuriken",7,0,1],["Spy's Shuriken",7,0,1],["Dual Shuriken",7,0,1],["Sting Shuriken",7,0,1],["Barb Shuriken",7,0,1],["Flame Shuriken",7,0,1],["Chakram",7,0,1],["Chopstick",7,0,1],["Hair Pin",7,0,1],["Caltrop",7,0,1],["Kaze's Needle",7,0,1],["Saizo's Star",7,0,1],["Kagero's Dart",7,0,1],["Bronze Bow",8,0,1],["Iron Bow",8,0,1],["Steel Bow",8,0,1],["Silver Bow",8,0,1],["Crescent Bow",8,0,1],["Iron Shortbow",8,0,0],["Steel Shortbow",8,0,0],["Silver Shortbow",8,0,0],["Mini Bow",8,0,1],["Killer Bow",8,0,1],["Blessed Bow",8,0,1],["Shining Bow",8,0,1],["Rubber Bow",8,0,1],["Violin Bow",8,0,1],["Cupid Bow",8,0,1],["Hunter's Bow",8,0,1],["Anna's Bow",8,0,1],["Niles's Bow",8,0,1],["Brass Yumi",9,0,1],["Iron Yumi",9,0,1],["Steel Yumi",9,0,1],["Silver Yumi",9,0,1],["Spy's Yumi",9,0,1],["Iron Hankyu",9,0,0],["Steel Hankyu",9,0,0],["Silver Hankyu",9,0,0],["Dual Yumi",9,0,1],["Illusory Yumi",9,0,1],["Surefire Yumi",9,0,1],["Pursuer",9,0,1],["Fujin Yumi",9,0,0],["Fujin Yumi",9,0,0],["Skadi",9,0,0],["Bamboo Yumi",9,0,1],["Harp Yumi",9,0,1],["Raider Yumi",9,0,1],["Spellbane Yumi",9,0,1],["Sidelong Yumi",9,0,1],["Mikoto's Yumi",9,0,1],["Setsuna's Yumi",9,0,1],["Fire",10,0,1],["Thunder",10,0,1],["Fimbulvetr",10,0,1],["Ragnarok",10,0,1],["Ginnungagap",10,0,1],["Lightning",10,0,1],["Mjölnir",10,0,1],["Nosferatu",10,0,1],["Excalibur",10,0,1],["Brynhildr",10,0,0],["Ember",10,0,1],["Missiletainn",10,0,1],["Disrobing Gale",10,0,1],["Speed Thunder",10,0,1],["Moonlight",10,0,1],["Iago's Tome",10,0,1],["Odin's Grimoire",10,0,1],["Rat Spirit",11,0,1],["Ox Spirit",11,0,1],["Tiger Spirit",11,0,1],["Rabbit Spirit",11,0,1],["Dragon Spirit",11,0,1],["Calamity Gate",11,0,1],["Snake Spirit",11,0,1],["Horse Spirit",11,0,1],["Sheep Spirit",11,0,1],["Paper",11,0,1],["Malevolent Text",11,0,1],["Monkey Spirit",11,0,1],["Bird Spirit",11,0,1],["Ink Painting",11,0,1],["Izana's Scroll",11,0,1],["Heal",12,20,1],["Mend",12,15,1],["Physic",12,5,1],["Recover",12,5,1],["Fortify",12,2,1],["Freeze",12,4,1],["Enfeeble",12,4,1],["Entrap",12,2,1],["Entrap",12,1,0],["Bifröst",12,1,1],["Candy Cane",12,5,1],["Mushroom Staff",12,5,1],["Bouquet Staff",12,3,1],["Elise's Staff",12,1,1],["Lilith's Staff",12,1,1],["Bloom Festal",13,20,1],["Sun Festal",13,15,1],["Wane Festal",13,5,1],["Moon Festal",13,5,1],["Great Festal",13,2,1],["Rescue",13,2,1],["Silence",13,4,1],["Hexing Rod",13,3,1],["Lantern",13,5,1],["Dumpling Rod",13,3,1],["Bamboo Branch",13,3,1],["Sakura's Rod",13,10,1],["Purification Rod",13,1,1],["Dragonstone",14,0,0],["Dragonstone+",14,0,0],["Beaststone",15,0,0],["Beastrune",15,0,0],["Beaststone+",15,0,0],["Draconic Rage",16,0,0],["Dark Breath",16,0,0],["Dragon Breath",16,0,0],["Dragon Breath",16,0,0],["Shackled Fist",17,0,0],["Gauntlet",17,0,0],["Rock",18,0,0],["Massive Rock",18,0,0],["Astral Breath",16,0,0],["Astral Blessing",12,0,1],["Vulnerary",20,3,1],["Concoction",20,2,1],["Elixir",20,1,1],["HP Tonic",20,1,1],["Strength Tonic",20,1,1],["Magic Tonic",20,1,1],["Skill Tonic",20,1,1],["Speed Tonic",20,1,1],["Luck Tonic",20,1,1],["Defense Tonic",20,1,1],["Resistance Tonic",20,1,1],["Azura's Salve",20,1,1],["Gunter's Potion",20,1,1],["Asugi's Confect",20,1,1],["Rainbow Tonic",20,1,1],["Seed of Trust",20,1,1],["Allegro Harp",20,1,1],["Shell Horn",20,1,1],["Saw",19,0,0],["Big Saw",19,0,0],["Door Key",20,1,1],["Chest Key",20,1,1],["Master Key",20,1,1],["Seraph Robe",20,1,1],["Energy Drop",20,1,1],["Spirit Dust",20,1,1],["Secret Book",20,1,1],["Speedwing",20,1,1],["Goddess Icon",20,1,1],["Dracoshield",20,1,1],["Talisman",20,1,1],["Dragon Herbs",20,1,1],["Boots",20,1,1],["Arms Scroll",20,1,1],["Master Seal",20,1,1],["Heart Seal",20,1,1],["Partner Seal",20,1,1],["Friendship Seal",20,1,1],["Eternal Seal",20,1,1],["Dread Scroll",20,1,1],["Ebon Wing",20,1,1],["Ganglari",0,0,0],["Gold Bar",20,0,1],["Battle Seal",20,0,0],["Visitation Seal",20,0,0],["Offspring Seal",20,1,1],["Sighting Lens",20,1,1],["Witch's Mark",20,1,1],["Paragon",20,1,1],["Armor Shield",20,1,1],["Beast Shield",20,1,1],["Winged Shield",20,1,1],["Point Blank",20,1,1],["Bold Stance",20,1,1],["Strengthtaker",20,1,1],["Magictaker",20,1,1],["Skilltaker",20,1,1],["Speedtaker",20,1,1],["Lucktaker",20,1,1],["Defensetaker",20,1,1],["Resistancetaker",20,1,1],["Master Emblem",20,0,0],["Falchion",0,0,1],["Ragnell",0,0,1],["Parallel Falchion",0,0,1],["Thoron",10,0,1],["Marth's Spatha",0,0,1],["Ike's Backup",0,0,1],["Lucina's Estoc",0,0,1],["Robin's Primer",10,0,1],["1000G",20,0,0],["2000G",20,0,0],["3000G",20,0,0],["5000G",20,0,0],["7000G",20,0,0],["10000G",20,0,0],["20000G",20,0,0],["Obstacle",20,0,0]],"types":["Sword","Katana","Lance","Naginata","Axe","Club","Dagger","Shuriken","Bow","Yumi","Tome","Scroll","Rod","Festal","Dragonstone","Beaststone","Breath","Fist","Rock","Saw","Item"]}''')
ITEMS, ITEM_TYPES = ITEMDB['items'], ITEMDB['types']      # [name, type, max uses (0 = none), offered]
NAMES = json.loads(r'''{"pid":{"PID_無し":"(none)","PID_プレイヤー男":"Corrin","PID_プレイヤー女":"Corrin","PID_ギュンター":"Gunter","PID_フェリシア":"Felicia","PID_ジョーカー":"Jakob","PID_リンカ":"Rinkah","PID_スズカゼ":"Kaze","PID_サクラ":"Sakura","PID_アクア":"Azura","PID_カザハナ":"Hana","PID_ツバキ":"Subaki","PID_サイラス":"Silas","PID_サイゾウ":"Saizo","PID_オロチ":"Orochi","PID_ヒノカ":"Hinoka","PID_アサマ":"Azama","PID_セツナ":"Setsuna","PID_ツクヨミ":"Hayato","PID_オボロ":"Oboro","PID_ヒナタ":"Hinata","PID_タクミ":"Takumi","PID_カゲロウ":"Kagero","PID_ユウギリ":"Reina","PID_ニシキ":"Kaden","PID_リョウマ":"Ryoma","PID_クリムゾン":"Scarlet","PID_アシュラ":"Shura","PID_エリーゼ":"Elise","PID_ハロルド":"Arthur","PID_エルフィ":"Effie","PID_オーディン":"Odin","PID_ゼロ":"Niles","PID_ニュクス":"Nyx","PID_カミラ":"Camilla","PID_ルーナ":"Selena","PID_ベルカ":"Beruka","PID_ラズワルド":"Laslow","PID_ピエリ":"Peri","PID_ブノワ":"Benny","PID_シャーロッテ":"Charlotte","PID_レオン":"Leo","PID_フランネル":"Keaton","PID_マークス":"Xander","PID_イザナ":"Izana","PID_フウガ":"Fuga","PID_ユキムラ":"Yukimura","PID_フローラ":"Flora","PID_モズメ":"Mozu","PID_カンナ男":"Kana","PID_カンナ女":"Kana","PID_シグレ":"Shigure","PID_ディーア":"Dwyer","PID_ゾフィー":"Sophie","PID_ミドリコ":"Midori","PID_シノノメ":"Shiro","PID_キサラギ":"Kiragi","PID_グレイ":"Asugi","PID_キヌ":"Selkie","PID_ヒサメ":"Hisame","PID_ミタマ":"Mitama","PID_マトイ":"Caeldori","PID_シャラ":"Rhajat","PID_ジークベルト":"Siegbert","PID_フォレオ":"Forrest","PID_イグニス":"Ignatius","PID_ベロア":"Velouria","PID_ルッツ":"Percy","PID_オフェリア":"Ophelia","PID_ソレイユ":"Soleil","PID_エポニーヌ":"Nina","PID_アンナ":"Anna","PID_捕獲_ダニエラ":"Daniela","PID_捕獲_ハイタカ":"Haitaka","PID_捕獲_クマゲラ":"Kumagera","PID_捕獲_ウィリアム":"Lloyd","PID_捕獲_ホルモン":"Llewelyn","PID_捕獲_ナハト":"Nichol","PID_捕獲_ドラジェ":"Candace","PID_捕獲_バンバ":"Tarba","PID_捕獲_ファンク":"Funke","PID_捕獲_ダイチ":"Daichi","PID_捕獲_ガザック":"Gazak","PID_捕獲_セノウ":"Senno","PID_捕獲_ヴァスハラ":"Zhara","PID_捕獲_パラディン男":"Captive","PID_捕獲_ソシアルナイト男":"Captive","PID_捕獲_グレートナイト男":"Captive","PID_捕獲_アーマーナイト男":"Captive","PID_捕獲_ジェネラル男":"Captive","PID_捕獲_バーサーカー男":"Captive","PID_捕獲_アクスファイター男":"Captive","PID_捕獲_ブレイブヒーロー男":"Captive","PID_捕獲_マーシナリー男":"Captive","PID_捕獲_ボウナイト男":"Captive","PID_捕獲_シーフ男":"Captive","PID_捕獲_アドベンチャラー男":"Captive","PID_捕獲_剣聖男":"Captive","PID_捕獲_侍男":"Captive","PID_捕獲_兵法者男":"Captive","PID_捕獲_修羅男":"Captive","PID_捕獲_鬼人男":"Captive","PID_捕獲_鍛冶男":"Captive","PID_捕獲_槍聖男":"Captive","PID_捕獲_槍術士男":"Captive","PID_捕獲_婆娑羅男":"Captive","PID_捕獲_呪い師男":"Captive","PID_捕獲_陰陽師男":"Captive","PID_捕獲_巫女女":"Captive","PID_捕獲_山伏男":"Captive","PID_捕獲_戦巫女女":"Captive","PID_捕獲_聖天馬武者女":"Captive","PID_捕獲_天馬武者女":"Captive","PID_捕獲_金鵄武者女":"Captive","PID_捕獲_弓使い男":"Captive","PID_捕獲_弓聖男":"Captive","PID_捕獲_ドラゴンマスター男":"Captive","PID_捕獲_ドラゴンナイト男":"Captive","PID_捕獲_レヴナントナイト男":"Captive","PID_捕獲_上忍男":"Captive","PID_捕獲_忍男":"Captive","PID_捕獲_絡繰師男":"Captive","PID_捕獲_薬商人男":"Captive","PID_捕獲_大商人男":"Captive","PID_捕獲_ソーサラー男":"Captive","PID_捕獲_ダークマージ男":"Captive","PID_捕獲_ダークナイト男":"Captive","PID_捕獲_ストラテジスト女":"Captive","PID_捕獲_ロッドナイト女":"Captive","PID_捕獲_メイド女":"Captive","PID_捕獲_村人男":"Captive","PID_捕獲_ランサー男":"Captive","PID_絆_白白_01":"Gin","PID_絆_白白_02":"Azuki","PID_絆_白白_03":"Hakuto","PID_絆_白白_04":"Kureha","PID_絆_白白_05":"Sango","PID_絆_白白_06":"Himawari","PID_絆_白白_07":"Kogane","PID_絆_白白_08":"Ai","PID_絆_白白_09":"Tetsu","PID_絆_白白_10":"Tokiwa","PID_絆_白白_11":"Suzaku","PID_絆_白白_12":"Chigusa","PID_絆_白白_13":"Renga","PID_絆_白白_14":"Moegi","PID_絆_白白_15":"Kohaku","PID_絆_白白_16":"Murasaki","PID_絆_白白_17":"Momotaro","PID_絆_白白_18":"Sumire","PID_絆_黒黒_01":"Rusty","PID_絆_黒黒_02":"Amber","PID_絆_黒黒_03":"Auburn","PID_絆_黒黒_04":"Coral","PID_絆_黒黒_05":"Hunter","PID_絆_黒黒_06":"Hazel","PID_絆_黒黒_07":"Cyan","PID_絆_黒黒_08":"Fuchsia","PID_絆_黒黒_09":"Jett","PID_絆_黒黒_10":"Olive","PID_絆_黒黒_11":"Slate","PID_絆_黒黒_12":"Violet","PID_絆_黒黒_13":"Sterling","PID_絆_黒黒_14":"Ruby","PID_絆_黒黒_15":"Tanner","PID_絆_黒黒_16":"Kelly","PID_絆_黒黒_17":"Teale","PID_絆_黒黒_18":"Magenta","PID_絆_白黒_01":"Naoki","PID_絆_白黒_02":"Shizuku","PID_絆_白黒_03":"Kaito","PID_絆_白黒_04":"Wakaba","PID_絆_白黒_05":"Yukio","PID_絆_白黒_06":"Ibuki","PID_絆_白黒_07":"Riku","PID_絆_白黒_08":"Hibari","PID_絆_白黒_09":"Minato","PID_絆_白黒_10":"Aspen","PID_絆_白黒_11":"Cypress","PID_絆_白黒_12":"Daisy","PID_絆_白黒_13":"Thorn","PID_絆_白黒_14":"Primrose","PID_絆_白黒_15":"Quill","PID_絆_白黒_16":"Willow","PID_絆_白黒_17":"Flint","PID_絆_白黒_18":"Sequoia","PID_絆_白透_01":"Shoga","PID_絆_白透_02":"Anzu","PID_絆_白透_03":"Inaho","PID_絆_白透_04":"Yuzu","PID_絆_白透_05":"Mugi","PID_絆_白透_06":"Umeko","PID_絆_白透_07":"Nori","PID_絆_白透_08":"Kurumi","PID_絆_白透_09":"Naruto","PID_絆_白透_10":"Ringo","PID_絆_白透_11":"Shoya","PID_絆_白透_12":"Kiku","PID_絆_白透_13":"Katsuo","PID_絆_白透_14":"Ayu","PID_絆_白透_15":"Takeshi","PID_絆_白透_16":"Mizuna","PID_絆_白透_17":"Koumei","PID_絆_白透_18":"Shiori","PID_絆_黒透_01":"Sorrel","PID_絆_黒透_02":"Rosemary","PID_絆_黒透_03":"Bay","PID_絆_黒透_04":"Anise","PID_絆_黒透_05":"Saffron","PID_絆_黒透_06":"Pepper","PID_絆_黒透_07":"Basil","PID_絆_黒透_08":"Ginger","PID_絆_黒透_09":"Clove","PID_絆_黒透_10":"Mint","PID_絆_黒透_11":"Caraway","PID_絆_黒透_12":"Thyme","PID_絆_黒透_13":"Sage","PID_絆_黒透_14":"Cassia","PID_絆_黒透_15":"Dillan","PID_絆_黒透_16":"Lavender","PID_絆_黒透_17":"Fenn","PID_絆_黒透_18":"Perilla","PID_絆_透透_01":"Dimitri","PID_絆_透透_02":"Alexa","PID_絆_透透_03":"Galen","PID_絆_透透_04":"Althaea","PID_絆_透透_05":"Damien","PID_絆_透透_06":"Jacynth","PID_絆_透透_07":"Orion","PID_絆_透透_08":"Sophia","PID_絆_透透_09":"George","PID_絆_透透_10":"Eva","PID_絆_透透_11":"Theo","PID_絆_透透_12":"Helene","PID_絆_透透_13":"Spiro","PID_絆_透透_14":"Odele","PID_絆_透透_15":"Peter","PID_絆_透透_16":"Rhoda","PID_絆_透透_17":"Lukas","PID_絆_透透_18":"Charis","PID_魔物下級0":"Ruffian","PID_魔物下級1":"Ruffian","PID_魔物上級0":"Ruffian","PID_魔物上級1":"Ruffian","PID_闘技者":"Opponent","PID_CASTLE_リリス":"Lilith","PID_CASTLE_白村人男":"Shopkeep","PID_CASTLE_白村人女":"Shopkeep","PID_CASTLE_黒村人男":"Shopkeep","PID_CASTLE_黒村人女":"Shopkeep","PID_マルス":"Marth","PID_アイク":"Ike","PID_ルキナ":"Lucina","PID_ルフレ":"Robin","PID_不明":"Outrealmer"},"jid":{"JID_無し男":"(none)","JID_ダークブラッド男":"Nohr Noble","JID_ダークブラッド女":"Nohr Noble","JID_ダークプリンス男":"Nohr Prince","JID_ダークプリンセス女":"Nohr Princess","JID_白の血族男":"Hoshido Noble","JID_白の血族女":"Hoshido Noble","JID_パラディン男":"Paladin","JID_パラディン女":"Paladin","JID_ソシアルナイト男":"Cavalier","JID_ソシアルナイト女":"Cavalier","JID_グレートナイト男":"Great Knight","JID_グレートナイト女":"Great Knight","JID_アーマーナイト男":"Knight","JID_アーマーナイト女":"Knight","JID_ジェネラル男":"General","JID_ジェネラル女":"General","JID_バーサーカー男":"Berserker","JID_バーサーカー女":"Berserker","JID_アクスファイター男":"Fighter","JID_アクスファイター女":"Fighter","JID_ブレイブヒーロー男":"Hero","JID_ブレイブヒーロー女":"Hero","JID_マーシナリー男":"Mercenary","JID_マーシナリー女":"Mercenary","JID_ボウナイト男":"Bow Knight","JID_ボウナイト女":"Bow Knight","JID_シーフ男":"Outlaw","JID_シーフ女":"Outlaw","JID_アドベンチャラー男":"Adventurer","JID_アドベンチャラー女":"Adventurer","JID_剣聖男":"Swordmaster","JID_剣聖女":"Swordmaster","JID_侍男":"Samurai","JID_侍女":"Samurai","JID_兵法者男":"Master of Arms","JID_兵法者女":"Master of Arms","JID_修羅男":"Oni Chieftain","JID_修羅女":"Oni Chieftain","JID_鬼人男":"Oni Savage","JID_鬼人女":"Oni Savage","JID_鍛冶男":"Blacksmith","JID_鍛冶女":"Blacksmith","JID_槍聖男":"Spear Master","JID_槍聖女":"Spear Master","JID_槍術士男":"Spear Fighter","JID_槍術士女":"Spear Fighter","JID_婆娑羅男":"Basara","JID_婆娑羅女":"Basara","JID_呪い師男":"Diviner","JID_呪い師女":"Diviner","JID_陰陽師男":"Onmyoji","JID_陰陽師女":"Onmyoji","JID_修験者男":"Monk","JID_巫女女":"Shrine Maiden","JID_山伏男":"Great Master","JID_戦巫女女":"Priestess","JID_聖天馬武者男":"Falcon Knight","JID_聖天馬武者女":"Falcon Knight","JID_天馬武者男":"Sky Knight","JID_天馬武者女":"Sky Knight","JID_金鵄武者男":"Kinshi Knight","JID_金鵄武者女":"Kinshi Knight","JID_弓使い男":"Archer","JID_弓使い女":"Archer","JID_弓聖男":"Sniper","JID_弓聖女":"Sniper","JID_ドラゴンマスター男":"Wyvern Lord","JID_ドラゴンマスター女":"Wyvern Lord","JID_ドラゴンナイト男":"Wyvern Rider","JID_ドラゴンナイト女":"Wyvern Rider","JID_レヴナントナイト男":"Malig Knight","JID_レヴナントナイト女":"Malig Knight","JID_上忍男":"Master Ninja","JID_上忍女":"Master Ninja","JID_忍男":"Ninja","JID_忍女":"Ninja","JID_絡繰師男":"Mechanist","JID_絡繰師女":"Mechanist","JID_薬商人男":"Apothecary","JID_薬商人女":"Apothecary","JID_大商人男":"Merchant","JID_大商人女":"Merchant","JID_ソーサラー男":"Sorcerer","JID_ソーサラー女":"Sorcerer","JID_ダークマージ男":"Dark Mage","JID_ダークマージ女":"Dark Mage","JID_ダークナイト男":"Dark Knight","JID_ダークナイト女":"Dark Knight","JID_ストラテジスト男":"Strategist","JID_ストラテジスト女":"Strategist","JID_ロッドナイト男":"Troubadour","JID_ロッドナイト女":"Troubadour","JID_バトラー男":"Butler","JID_メイド女":"Maid","JID_ガルー男":"Wolfskin","JID_ガルー女":"Wolfskin","JID_マーナガルム男":"Wolfssegner","JID_マーナガルム女":"Wolfssegner","JID_妖狐男":"Kitsune","JID_妖狐女":"Kitsune","JID_九尾の狐男":"Nine-Tails","JID_九尾の狐女":"Nine-Tails","JID_歌姫女":"Songstress","JID_村人男":"Villager","JID_村人女":"Villager","JID_ランサー男":"Lancer","JID_ノスフェラトゥ男":"Faceless","JID_ゴーレム男":"Stoneborn","JID_絡繰人形男":"Automaton","JID_星竜女":"Astral Dragon","JID_竜男":"Feral Dragon","JID_竜女":"Feral Dragon","JID_暗夜竜男":"Blight Dragon","JID_透魔竜１男":"Silent Dragon","JID_透魔竜２男":"Silent Dragon","JID_ダークロード男":"Nohrian King","JID_水の眷属男":"Empty Vessel","JID_魔戦士男":"Dread Fighter","JID_魔戦士女":"Dread Fighter","JID_ダークペガサス男":"Dark Falcon","JID_ダークペガサス女":"Dark Falcon","JID_シューター男":"Ballistician","JID_魔女女":"Witch","JID_スターロード男":"Lodestar","JID_ヴァンガード男":"Vanguard","JID_マスターロード女":"Great Lord","JID_神軍師男":"Grandmaster","JID_不明男":"Outrealm Class"}}''')
# Forging (checked against the game): a weapon's forge level lives in its slot flags bits 8..13 (where other items keep
# their uses); the smithy stops at +7 (0x3C36C0). Forgeable = the game's CanForge 0x53BB48 (weapon, not unforgeable /
# valuable / can't-unequip, weapon kind has an ore). Bonus = curve table [curve*10 + level] bytes 1/2/3 added to
# Mt / Hit / Crit (0x53BF04 / 0x53BCF4 / 0x53B7A4); slot flag 0x80 switches the bonus off, 0x7F holds a name record.
FORGE = json.loads(r'''{"items":{"1":[4,100,0,1,2],"2":[6,90,0,0,2],"3":[9,85,0,0,2],"4":[12,90,0,0,2],"5":[6,75,0,0,2],"6":[6,90,0,0,2],"7":[9,85,0,0,2],"8":[12,90,0,0,2],"9":[9,95,0,0,2],"10":[9,95,0,0,2],"11":[6,85,25,0,2],"12":[11,80,0,1,2],"15":[1,110,0,0,2],"16":[1,85,10,0,2],"17":[5,85,0,0,2],"18":[14,85,0,0,2],"19":[7,90,10,0,2],"20":[8,80,0,0,2],"21":[4,100,0,1,2],"22":[6,90,0,0,2],"23":[9,85,0,0,2],"24":[12,90,0,0,2],"25":[9,90,0,0,2],"26":[6,90,0,0,2],"27":[9,85,0,0,2],"28":[12,90,0,0,2],"29":[5,85,0,1,2],"30":[10,75,0,0,2],"31":[7,75,0,0,2],"32":[8,75,5,0,2],"33":[6,80,0,0,2],"34":[5,80,0,0,2],"35":[18,95,0,0,2],"44":[1,110,0,0,2],"45":[1,85,10,0,2],"46":[5,85,0,0,2],"47":[3,85,0,0,2],"48":[2,85,0,0,2],"49":[6,90,0,0,2],"50":[9,85,0,0,2],"51":[5,90,0,1,2],"52":[7,80,0,0,2],"53":[10,75,0,0,2],"54":[14,80,0,0,2],"55":[7,65,0,0,2],"56":[7,80,0,0,2],"57":[10,75,0,0,2],"58":[14,80,0,0,2],"59":[6,75,0,1,2],"60":[12,65,0,0,2],"61":[10,85,0,0,2],"62":[7,75,25,0,2],"63":[6,70,0,0,2],"64":[2,100,0,0,2],"65":[5,85,0,0,2],"66":[1,80,0,0,2],"67":[12,90,0,1,2],"68":[16,65,0,0,2],"69":[2,75,10,0,2],"70":[4,90,0,1,2],"71":[6,80,0,0,2],"72":[9,75,0,0,2],"73":[13,80,0,0,2],"74":[9,90,0,0,2],"75":[6,80,0,0,2],"76":[9,75,0,0,2],"77":[13,80,0,0,2],"78":[7,65,0,0,2],"79":[8,65,5,0,2],"80":[5,75,0,0,2],"81":[11,70,0,1,2],"82":[19,85,0,0,2],"83":[1,100,0,0,2],"84":[11,55,10,0,2],"85":[5,75,0,0,2],"86":[15,100,10,0,2],"87":[8,75,0,0,2],"88":[4,85,0,0,2],"89":[14,75,10,0,2],"90":[6,80,0,0,2],"91":[8,70,0,0,2],"92":[12,65,0,0,2],"93":[16,70,0,0,2],"94":[8,55,0,0,2],"95":[8,70,0,0,2],"96":[12,65,0,0,2],"97":[16,70,0,0,2],"98":[7,65,0,1,2],"99":[14,55,0,0,2],"100":[12,75,0,0,2],"101":[14,65,0,1,2],"102":[8,65,25,0,2],"103":[22,75,15,0,2],"104":[21,90,10,0,2],"105":[3,90,0,0,2],"106":[9,60,0,0,2],"107":[7,65,0,0,2],"108":[17,90,0,0,2],"109":[12,80,0,0,2],"110":[10,65,0,0,2],"111":[13,60,30,0,2],"112":[5,85,0,1,2],"113":[6,75,5,0,2],"114":[10,70,5,0,2],"115":[14,75,5,0,2],"116":[10,75,5,0,2],"117":[6,75,5,0,2],"118":[10,70,5,0,2],"119":[14,75,5,0,2],"120":[6,70,0,1,2],"121":[12,60,5,0,2],"122":[10,60,5,0,2],"123":[9,60,10,0,2],"124":[6,45,55,0,2],"125":[1,95,5,0,2],"126":[5,70,5,0,2],"127":[3,80,5,0,2],"128":[8,75,15,0,2],"129":[16,55,15,0,2],"130":[13,80,5,0,2],"131":[2,100,0,1,2],"132":[4,90,0,0,2],"133":[7,85,0,0,2],"134":[10,90,0,0,2],"135":[4,75,0,0,2],"136":[4,85,0,0,2],"137":[7,95,0,0,2],"138":[3,80,0,0,2],"139":[1,110,0,0,2],"140":[3,80,0,0,2],"141":[3,85,0,0,2],"142":[5,70,0,0,2],"143":[11,110,0,0,2],"144":[4,85,0,0,2],"145":[8,100,5,0,2],"146":[2,95,0,1,2],"147":[4,85,0,0,2],"148":[7,80,0,0,2],"149":[10,85,0,0,2],"150":[1,70,0,0,2],"151":[6,70,5,0,2],"152":[7,90,0,0,2],"153":[4,80,25,0,2],"154":[9,75,0,1,2],"155":[11,95,10,0,2],"156":[1,105,0,0,2],"157":[5,80,0,0,2],"158":[5,95,5,0,2],"159":[3,90,0,0,2],"160":[3,90,0,0,2],"161":[1,80,0,0,2],"162":[6,90,0,1,2],"163":[8,80,0,0,2],"164":[11,75,0,0,2],"165":[15,80,0,0,2],"166":[8,65,0,0,2],"167":[8,80,0,0,2],"168":[11,75,0,0,2],"169":[15,80,0,0,2],"170":[7,75,0,0,2],"171":[7,75,25,0,2],"172":[7,70,0,0,2],"173":[13,70,0,1,2],"174":[3,100,0,0,2],"175":[6,75,0,0,2],"176":[1,100,0,0,2],"177":[6,85,0,0,2],"178":[8,120,0,0,2],"179":[4,75,0,0,2],"180":[7,80,0,1,2],"181":[9,70,0,0,2],"182":[12,65,0,0,2],"183":[16,70,0,0,2],"184":[5,55,0,0,2],"185":[9,70,0,0,2],"186":[12,65,0,0,2],"187":[16,70,0,0,2],"188":[11,55,5,0,2],"189":[8,65,0,0,2],"190":[10,120,0,0,2],"191":[22,80,10,0,2],"194":[15,95,-10,0,2],"195":[4,90,0,0,2],"196":[6,65,0,0,2],"197":[6,65,0,0,2],"198":[5,60,0,0,2],"199":[3,65,0,0,2],"200":[13,65,0,0,2],"201":[7,55,0,0,2],"202":[3,90,0,1,2],"203":[5,80,0,0,2],"204":[8,75,0,0,2],"205":[11,80,0,0,2],"206":[15,65,0,0,2],"207":[1,75,0,0,2],"208":[5,75,25,0,2],"209":[7,70,0,1,2],"210":[12,90,25,0,2],"212":[1,100,0,0,2],"213":[9,70,10,0,2],"214":[4,75,0,0,2],"215":[9,70,5,0,2],"216":[4,70,0,0,2],"217":[7,85,0,0,2],"218":[9,65,20,0,2],"219":[3,85,0,1,2],"220":[5,75,0,0,2],"221":[8,70,0,0,2],"222":[11,75,0,0,2],"223":[11,85,10,0,2],"224":[7,70,5,0,2],"225":[5,60,0,0,2],"226":[4,70,0,0,2],"227":[5,70,0,0,2],"228":[1,95,0,0,2],"229":[10,50,10,0,2],"230":[4,80,0,0,2],"231":[5,75,0,0,2],"232":[9,90,0,0,2],"233":[5,85,0,0,2],"318":[16,90,5,0,2],"343":[9,75,0,0,2],"344":[10,70,0,0,2],"345":[7,75,0,0,2],"346":[7,65,5,0,2]},"curves":[[[0,0,0,0],[1,2,0,0],[2,4,2,0],[3,6,4,1],[4,8,6,3],[5,9,10,6],[6,10,15,10],[7,11,20,15],[0,0,0,0],[255,0,0,0]],[[0,0,0,0],[1,2,0,0],[2,4,2,0],[3,6,5,0],[4,8,9,0],[5,9,15,0],[6,10,22,0],[7,11,30,0],[0,0,0,0],[255,0,0,0]],[[0,0,0,0],[1,1,2,0],[2,2,5,0],[3,3,7,0],[4,4,10,0],[5,5,12,0],[6,6,15,0],[7,7,17,0],[8,8,20,0],[9,9,22,0]]],"weapon_types":[0,1,2,3,4,5,6,7,8,9,10,11,14,15,16,17,18,19],"max":7}''')
FORGE_ITEMS = {int(k): v for k, v in FORGE['items'].items()}
FORGE_MAX = FORGE['max']
WEAPON_TYPES = set(FORGE['weapon_types'])

def forge_info(idx, fl):
    """-> dict(level, can, mt, hit, crit) for a weapon slot, or None for non-weapons."""
    if not 0 < idx < len(ITEMS) or ITEMS[idx][1] not in WEAPON_TYPES:
        return None
    lv = (fl >> 8) & 0x3F
    f = FORGE_ITEMS.get(idx)
    out = {'level': lv, 'can': bool(f) and not fl & 0xFF, 'named': bool(fl & 0x7F), 'off': bool(fl & 0x80)}
    if f:
        mt, hit, crit = f[0], f[1], f[2]
        if (lv or (fl & 0x7F) >= 2) and not fl & 0x80:
            c = FORGE['curves'][f[4] if (fl & 0x7F) == 1 else f[3]]
            b = c[lv] if lv < len(c) else [0, 0, 0, 0]
            mt, hit, crit = mt + b[1], hit + b[2], crit + b[3]
        out.update(mt=mt, hit=hit, crit=crit)
    return out

# ------------------------------------------------------------------ mod settings (code.ips generator)
PATCHES = json.loads(r'''[{"cave_addr":6359952,"cave":"464531344d4f4431a40097e5000050e32a00000a0800d0e5000050e303005013040050132500001a0060a0e300b08de504b08de50030a0e30020a0e30610a0e10700a0e1857dfceb0040a0e10610a0e10700a0e1958dfceb040040e0b30000eb010050e10100a0c1000050e30f0000da062087e0c810d2e5003081e0e00051e30100002adf0053e3df30a0c3010043e0c830c2e59c1097e5d618d1e13031d7e5010053e1e010d2c5001081c0e010c2c5016086e2080056e3dbffffbae51ef7ea0060a0e31eff2fe1fe10a0e30120a0e3120611e10900000aa41095e5000051e30600000a0810d1e5000051e303005113040051130100001a870000ea7080bde8630050e36300a0c37080bde8e00050e30a00002a800050e31eff2f31a41091e5000051e30500000a0810d1e5000051e303005113040051130000001a1eff2fe1010c40e21eff2fe101402de90100a0e10510a0e1ecffffeb0010a0e10180bde8c910d5e5f7ffffeaca10d5e5f5ffffeacb10d5e5f3ffffeacc10d5e5f1ffffeacd10d5e5efffffeace10d5e5edffffeacf10d5e5ebffffeac810d1e5e9ffffea02402de9c800d0e50610a0e1d6ffffeb0280bde802402de9c800d0e50710a0e1d1ffffeb0280bde802402de9c800d0e50510a0e1ccffffeb0280bde8a4c090e500005ce30e00000a08c0dce500005ce303005c1304005c130900001a0ac0a0e314309de520409fe5040053e10040a0e10100000a910c01e0010000ea01c04ce2921c21e0640051e31eff2fe1304d1b00a4c090e500005ce30600000a08c0dce500005ce303005c1304005c130100001a0ac0a0e3920c02e07b12f7ea70402de90040a0e10150a0e10a60a0e30400a0e10510a0e1020000eb016056e2faffff1a7080bde8f0412de9370df7eaff502de97c409fe5005094e5000055e31a00000a086094e5400056e30060a0830c7084e260309fe5016056e2100000ba040097e4041097e40a0d51e30c00008a012087e0032082e20320c2e3030052e10700008a010650e30300003a011051e201c0d7a401c0c0a4fbffffaa0270a0e1ecffffea045084e50000a0e3000084e5ff50bde85ecfebea80ad770000b0770004008fe20600d0e77080bde800c8c8c8c8c8c8c804108fe20610d1e71eff2fe10a0a0a0a0a0a0a0a","fields":{"cap_mask":200,"exp_mult":508,"wexp_mult":592,"sup_mult":616,"cap_tab":808,"lvl_tab":828},"link_check":[[1065528,"f73214eb"],[6360604,"ff502de97c409fe5005094e5000055e31a00000a086094e5400056e30060a0830c7084e260309fe5016056e2100000ba040097e4041097e40a0d51e30c00008a012087e0032082e20320c2e3030052e10700008a010650e30300003a011051e201c0d7a401c0c0a4fbffffaa0270a0e1ecffffea045084e50000a0e3000084e5ff50bde85ecfebea80ad770000b07700"]],"hooks":{"lvl":[[4032192,"34e108eb","0060a0e3"]],"cap_core":[[5456560,"687203ea","630050e3"],[4034012,"d1df08eb","d81cd1e1"],[4034204,"a3df08eb","d80cd0e1"],[4034272,"97df08eb","d80cd0e1"],[4033092,"c3e008eb","d80cd0e1"]],"exp":[[5430688,"f18b03eb","640051e3"]],"wexp":[[1787068,"3f7211ea","c68408ea"],[1788036,"4d7111eb","d48308eb"],[4398660,"dd7b07eb","648efeeb"]],"sup":[[4014840,"bbf208ea","f0412de9"]],"link":[[1065528,"f73214eb","780200eb"]],"pw_corrin":[[5429640,"180000ea","1800000a"]],"pw_takumi":[[5429940,"180000ea","1800000a"]],"pw_ryoma":[[5430068,"170000ea","1700000a"]],"pw_leo":[[5430192,"180000ea","1800000a"]],"pw_xander":[[5430320,"180000ea","1800000a"]],"pw_ophelia":[[5430448,"180000ea","1800000a"]],"cap_stat1":[[5419988,"459603eb","d91cd5e1"],[5420424,"ff0054e3","630054e3"],[5420428,"ff40a0c3","6340a0c3"]],"cap_stat2":[[5419152,"189703eb","da1cd5e1"],[5419540,"ff0054e3","630054e3"],[5419544,"ff40a0c3","6340a0c3"]],"cap_stat3":[[5426844,"978f03eb","db1cd5e1"],[5427236,"ff0054e3","630054e3"],[5427240,"ff40a0c3","6340a0c3"]],"cap_stat4":[[5432416,"288a03eb","dc1cd5e1"],[5432876,"ff0054e3","630054e3"],[5432880,"ff40a0c3","6340a0c3"]],"cap_stat5":[[5425132,"479103eb","dd1cd5e1"],[5425524,"ff0054e3","630054e3"],[5425528,"ff40a0c3","6340a0c3"]],"cap_stat6":[[5417928,"529803eb","de1cd5e1"],[5418312,"ff0054e3","630054e3"],[5418316,"ff40a0c3","6340a0c3"]],"cap_stat7":[[5425916,"879003eb","df1cd5e1"],[5426280,"ff0054e3","630054e3"],[5426284,"ff40a0c3","6340a0c3"]]},"default":{"lvl_on":true,"lvl_bonuses":[10,10,10,10,10,10,10,10],"cap_on":true,"cap_values":[200,200,200,200,200,200,200],"cap_stats":[1,2,3,4,5,6,7],"exp_on":true,"exp_mult":10,"wexp_on":true,"wexp_mult":10,"sup_on":true,"sup_mult":10,"link_on":true,"pw_on":true,"pw_owners":["corrin","takumi","ryoma","leo","xander","ophelia"]},"ranges":{"exp_mult":[1,255],"wexp_mult":[1,255],"sup_mult":[1,255]},"cap_range":[1,223],"lvl_range":[0,255]},{"cave_addr":6359952,"cave":"464531344d4f4431a40097e5000050e32a00000a0800d0e5000050e303005013040050132500001a0060a0e300b08de504b08de50030a0e30020a0e30610a0e10700a0e1857dfceb0040a0e10610a0e10700a0e1958dfceb040040e00a10a0e3010050e10100a0c1000050e30f0000da062087e0c810d2e5003081e0e00051e30100002adf0053e3df30a0c3010043e0c830c2e59c1097e5d618d1e13031d7e5010053e1e010d2c5001081c0e010c2c5016086e2080056e3dbffffbae51ef7ea0060a0e31eff2fe1fe10a0e30120a0e3120611e10900000aa41095e5000051e30600000a0810d1e5000051e303005113040051130100001a870000ea7080bde8630050e36300a0c37080bde8e00050e30a00002a800050e31eff2f31a41091e5000051e30500000a0810d1e5000051e303005113040051130000001a1eff2fe1010c40e21eff2fe101402de90100a0e10510a0e1ecffffeb0010a0e10180bde8c910d5e5f7ffffeaca10d5e5f5ffffeacb10d5e5f3ffffeacc10d5e5f1ffffeacd10d5e5efffffeace10d5e5edffffeacf10d5e5ebffffeac810d1e5e9ffffea02402de9c800d0e50610a0e1d6ffffeb0280bde802402de9c800d0e50710a0e1d1ffffeb0280bde802402de9c800d0e50510a0e1ccffffeb0280bde8a4c090e500005ce30e00000a08c0dce500005ce303005c1304005c130900001a0ac0a0e314309de520409fe5040053e10040a0e10100000a910c01e0010000ea01c04ce2921c21e0640051e31eff2fe1304d1b00a4c090e500005ce30600000a08c0dce500005ce303005c1304005c130100001a0ac0a0e3920c02e07b12f7ea70402de90040a0e10150a0e10a60a0e30400a0e10510a0e1020000eb016056e2faffff1a7080bde8f0412de9370df7eaff502de97c409fe5005094e5000055e31a00000a086094e5400056e30060a0830c7084e260309fe5016056e2100000ba040097e4041097e40a0d51e30c00008a012087e0032082e20320c2e3030052e10700008a010650e30300003a011051e201c0d7a401c0c0a4fbffffaa0270a0e1ecffffea045084e50000a0e3000084e5ff50bde85ecfebea80ad770000b0770004008fe20600d0e77080bde800c8c8c8c8c8c8c8","fields":{"lvl_bonus":92,"cap_mask":200,"exp_mult":508,"wexp_mult":592,"sup_mult":616,"cap_tab":808},"link_check":[[1065528,"f73214eb"],[6360604,"ff502de97c409fe5005094e5000055e31a00000a086094e5400056e30060a0830c7084e260309fe5016056e2100000ba040097e4041097e40a0d51e30c00008a012087e0032082e20320c2e3030052e10700008a010650e30300003a011051e201c0d7a401c0c0a4fbffffaa0270a0e1ecffffea045084e50000a0e3000084e5ff50bde85ecfebea80ad770000b07700"]],"hooks":{"lvl":[[4032192,"34e108eb","0060a0e3"]],"cap_core":[[5456560,"687203ea","630050e3"],[4034012,"d1df08eb","d81cd1e1"],[4034204,"a3df08eb","d80cd0e1"],[4034272,"97df08eb","d80cd0e1"],[4033092,"c3e008eb","d80cd0e1"]],"exp":[[5430688,"f18b03eb","640051e3"]],"wexp":[[1787068,"3f7211ea","c68408ea"],[1788036,"4d7111eb","d48308eb"],[4398660,"dd7b07eb","648efeeb"]],"sup":[[4014840,"bbf208ea","f0412de9"]],"link":[[1065528,"f73214eb","780200eb"]],"cap_stat1":[[5419988,"459603eb","d91cd5e1"],[5420424,"ff0054e3","630054e3"],[5420428,"ff40a0c3","6340a0c3"]],"cap_stat2":[[5419152,"189703eb","da1cd5e1"],[5419540,"ff0054e3","630054e3"],[5419544,"ff40a0c3","6340a0c3"]],"cap_stat3":[[5426844,"978f03eb","db1cd5e1"],[5427236,"ff0054e3","630054e3"],[5427240,"ff40a0c3","6340a0c3"]],"cap_stat4":[[5432416,"288a03eb","dc1cd5e1"],[5432876,"ff0054e3","630054e3"],[5432880,"ff40a0c3","6340a0c3"]],"cap_stat5":[[5425132,"479103eb","dd1cd5e1"],[5425524,"ff0054e3","630054e3"],[5425528,"ff40a0c3","6340a0c3"]],"cap_stat6":[[5417928,"529803eb","de1cd5e1"],[5418312,"ff0054e3","630054e3"],[5418316,"ff40a0c3","6340a0c3"]],"cap_stat7":[[5425916,"879003eb","df1cd5e1"],[5426280,"ff0054e3","630054e3"],[5426284,"ff40a0c3","6340a0c3"]]},"default":{"lvl_on":true,"lvl_bonus":10,"cap_on":true,"cap_values":[200,200,200,200,200,200,200],"cap_stats":[1,2,3,4,5,6,7],"exp_on":true,"exp_mult":10,"wexp_on":true,"wexp_mult":10,"sup_on":true,"sup_mult":10,"link_on":true},"ranges":{"lvl_bonus":[1,255],"exp_mult":[1,255],"wexp_mult":[1,255],"sup_mult":[1,255]},"cap_range":[1,223]},{"cave_addr":6359952,"cave":"464531344d4f4431a40097e5000050e32a00000a0800d0e5000050e303005013040050132500001a0060a0e300b08de504b08de50030a0e30020a0e30610a0e10700a0e1857dfceb0040a0e10610a0e10700a0e1958dfceb040040e00a10a0e3010050e10100a0c1000050e30f0000da062087e0c810d2e5003081e0e00051e30100002adf0053e3df30a0c3010043e0c830c2e59c1097e5d618d1e13031d7e5010053e1e010d2c5001081c0e010c2c5016086e2080056e3dbffffbae51ef7ea0060a0e31eff2fe1fe10a0e30120a0e3120611e10900000aa41095e5000051e30600000a0810d1e5000051e303005113040051130100001ac800a0e37080bde8630050e36300a0c37080bde8e00050e30a00002a800050e31eff2f31a41091e5000051e30500000a0810d1e5000051e303005113040051130000001a1eff2fe1010c40e21eff2fe101402de90100a0e10510a0e1ecffffeb0010a0e10180bde8c910d5e5f7ffffeaca10d5e5f5ffffeacb10d5e5f3ffffeacc10d5e5f1ffffeacd10d5e5efffffeace10d5e5edffffeacf10d5e5ebffffeac810d1e5e9ffffea02402de9c800d0e50610a0e1d6ffffeb0280bde802402de9c800d0e50710a0e1d1ffffeb0280bde802402de9c800d0e50510a0e1ccffffeb0280bde8a4c090e500005ce30e00000a08c0dce500005ce303005c1304005c130900001a0ac0a0e314309de520409fe5040053e10040a0e10100000a910c01e0010000ea01c04ce2921c21e0640051e31eff2fe1304d1b00a4c090e500005ce30600000a08c0dce500005ce303005c1304005c130100001a0ac0a0e3920c02e07b12f7ea70402de90040a0e10150a0e10a60a0e30400a0e10510a0e1020000eb016056e2faffff1a7080bde8f0412de9370df7eaff502de97c409fe5005094e5000055e31a00000a086094e5400056e30060a0830c7084e260309fe5016056e2100000ba040097e4041097e40a0d51e30c00008a012087e0032082e20320c2e3030052e10700008a010650e30300003a011051e201c0d7a401c0c0a4fbffffaa0270a0e1ecffffea045084e50000a0e3000084e5ff50bde85ecfebea80ad770000b07700","fields":{"lvl_bonus":92,"cap_mask":200,"cap_value":248,"exp_mult":508,"wexp_mult":592,"sup_mult":616},"link_check":[[1065528,"f73214eb"],[6360604,"ff502de97c409fe5005094e5000055e31a00000a086094e5400056e30060a0830c7084e260309fe5016056e2100000ba040097e4041097e40a0d51e30c00008a012087e0032082e20320c2e3030052e10700008a010650e30300003a011051e201c0d7a401c0c0a4fbffffaa0270a0e1ecffffea045084e50000a0e3000084e5ff50bde85ecfebea80ad770000b07700"]],"hooks":{"lvl":[[4032192,"34e108eb","0060a0e3"]],"cap_core":[[5456560,"687203ea","630050e3"],[4034012,"d1df08eb","d81cd1e1"],[4034204,"a3df08eb","d80cd0e1"],[4034272,"97df08eb","d80cd0e1"],[4033092,"c3e008eb","d80cd0e1"]],"exp":[[5430688,"f18b03eb","640051e3"]],"wexp":[[1787068,"3f7211ea","c68408ea"],[1788036,"4d7111eb","d48308eb"],[4398660,"dd7b07eb","648efeeb"]],"sup":[[4014840,"bbf208ea","f0412de9"]],"link":[[1065528,"f73214eb","780200eb"]],"cap_stat1":[[5419988,"459603eb","d91cd5e1"],[5420424,"ff0054e3","630054e3"],[5420428,"ff40a0c3","6340a0c3"]],"cap_stat2":[[5419152,"189703eb","da1cd5e1"],[5419540,"ff0054e3","630054e3"],[5419544,"ff40a0c3","6340a0c3"]],"cap_stat3":[[5426844,"978f03eb","db1cd5e1"],[5427236,"ff0054e3","630054e3"],[5427240,"ff40a0c3","6340a0c3"]],"cap_stat4":[[5432416,"288a03eb","dc1cd5e1"],[5432876,"ff0054e3","630054e3"],[5432880,"ff40a0c3","6340a0c3"]],"cap_stat5":[[5425132,"479103eb","dd1cd5e1"],[5425524,"ff0054e3","630054e3"],[5425528,"ff40a0c3","6340a0c3"]],"cap_stat6":[[5417928,"529803eb","de1cd5e1"],[5418312,"ff0054e3","630054e3"],[5418316,"ff40a0c3","6340a0c3"]],"cap_stat7":[[5425916,"879003eb","df1cd5e1"],[5426280,"ff0054e3","630054e3"],[5426284,"ff40a0c3","6340a0c3"]]},"default":{"lvl_on":true,"lvl_bonus":10,"cap_on":true,"cap_value":200,"cap_stats":[1,2,3,4,5,6,7],"exp_on":true,"exp_mult":10,"wexp_on":true,"wexp_mult":10,"sup_on":true,"sup_mult":10,"link_on":true},"ranges":{"lvl_bonus":[1,255],"cap_value":[1,223],"exp_mult":[1,255],"wexp_mult":[1,255],"sup_mult":[1,255]},"cap_range":[1,223]}]''')   # fixed-layout patch templates, newest first (built and tested with an assembler)
PATCH = PATCHES[0]                          # what the editor writes; older ones are only recognised
NUM_KEYS = ('exp_mult', 'wexp_mult', 'sup_mult')
ON_KEYS = ('lvl_on', 'exp_on', 'wexp_on', 'sup_on', 'cap_on', 'link_on', 'pw_on')
# Personal weapons: the patch turns one 'beq' per owner in CanUseItem (0x52D084) into 'b' (see build_patch.py).
PW_OWNERS = ('corrin', 'takumi', 'ryoma', 'leo', 'xander', 'ophelia')
PW_NAMES = dict(corrin='Corrin', takumi='Takumi', ryoma='Ryoma', leo='Leo', xander='Xander', ophelia='Ophelia')
PW_SITES = dict(corrin=0x52D988, takumi=0x52DAB4, ryoma=0x52DB34, leo=0x52DBB0, xander=0x52DC30, ophelia=0x52DCB0)
PW_ITEMS = {13: 'corrin', 36: 'corrin', 37: 'corrin', 38: 'corrin', 39: 'corrin', 40: 'corrin', 41: 'corrin', 42: 'corrin',
            43: 'ryoma', 14: 'xander', 192: 'takumi', 193: 'takumi', 211: 'leo', 213: 'ophelia'}   # item index -> owner
TABLES = ('cap_mask', 'cap_tab', 'lvl_tab')

def mod_norm(cfg):
    c = dict(PATCH['default']); c.update(cfg or {})
    if 'cap_value' in (cfg or {}) and 'cap_values' not in (cfg or {}):      # older single-cap settings
        c['cap_values'] = [cfg['cap_value']] * 7
    if 'lvl_bonus' in (cfg or {}) and 'lvl_bonuses' not in (cfg or {}):    # older single-bonus settings
        c['lvl_bonuses'] = [cfg['lvl_bonus']] * 8
    lo, hi = PATCH['cap_range']
    cv = [int(x) for x in c['cap_values']]
    if len(cv) != 7 or any(not lo <= v <= hi for v in cv):
        raise ValueError(f'each stat cap must be {lo}-{hi}')
    c['cap_values'] = cv
    lo, hi = PATCH['lvl_range']
    lb = [int(x) for x in c['lvl_bonuses']]
    if len(lb) != 8 or any(not lo <= v <= hi for v in lb):
        raise ValueError(f'each level-up bonus must be {lo}-{hi}')
    c['lvl_bonuses'] = lb
    for k, (lo, hi) in PATCH['ranges'].items():
        v = int(c[k])
        if not lo <= v <= hi:
            raise ValueError(f'{k} must be {lo}-{hi}')
        c[k] = v
    c['cap_stats'] = sorted({int(i) for i in c['cap_stats'] if 1 <= int(i) <= 7})
    own = set(c.get('pw_owners') or [])
    if own - set(PW_OWNERS):
        raise ValueError('unknown personal-weapon owner')
    c['pw_owners'] = [o for o in PW_OWNERS if o in own]
    for k in ON_KEYS:
        c[k] = bool(c[k])
    return {k: c[k] for k in PATCH['default']}

def mod_hook_on(c, g):
    if g.startswith('pw_'):
        return c['pw_on'] and g[3:] in c['pw_owners']
    if g.startswith('cap_stat'):
        return c['cap_on'] and int(g[8:]) in c['cap_stats']
    if g == 'cap_core':
        return c['cap_on'] and bool(c['cap_stats'])
    return c[g + '_on']

def mod_cave(c):
    cave = bytearray.fromhex(PATCH['cave']); F = PATCH['fields']
    for k in NUM_KEYS:
        cave[F[k]] = c[k]
    cave[F['cap_mask']] = sum(1 << i for i in c['cap_stats'])
    cave[F['cap_tab']:F['cap_tab'] + 8] = bytes([0] + c['cap_values'])
    cave[F['lvl_tab']:F['lvl_tab'] + 8] = bytes(c['lvl_bonuses'])
    return bytes(cave)

def mod_records(cfg):
    c = mod_norm(cfg)
    groups = [g for g in PATCH['hooks'] if mod_hook_on(c, g)]
    if not groups:
        return []
    recs = [(PATCH['cave_addr'], mod_cave(c))]
    for g in groups:
        recs += [(a, bytes.fromhex(n)) for a, n, _ in PATCH['hooks'][g]]
    return recs

def mod_make_ips(cfg):
    out = bytearray(b'PATCH')
    for a, data in sorted(mod_records(cfg)):
        off = a - 0x100000
        out += off.to_bytes(3, 'big') + len(data).to_bytes(2, 'big') + data
    return bytes(out + b'EOF')

def _decode(read, P):
    cave_t = bytes.fromhex(P['cave']); F = P['fields']
    cave = read(P['cave_addr'], len(cave_t))
    state = {}
    for g, hooks in P['hooks'].items():
        vals = []
        for a, n, orig in hooks:
            cur = read(a, len(n) // 2).hex()
            vals.append(True if cur == n else False if cur == orig else None)
        if None in vals or len(set(vals)) > 1:
            return None
        state[g] = vals[0]
    if not any(state.values()):
        return 'none' if cave == b'\0' * len(cave_t) or cave[:8] == cave_t[:8] else None
    nums = [k for k in F if k not in TABLES]
    var = {F[k] for k in nums} | {F['cap_mask']}
    if 'cap_tab' in F:
        var |= set(range(F['cap_tab'] + 1, F['cap_tab'] + 8))
    if 'lvl_tab' in F:
        var |= set(range(F['lvl_tab'], F['lvl_tab'] + 8))
    if any(cave[i] != cave_t[i] for i in range(len(cave_t)) if i not in var):
        return None
    c = {k: cave[F[k]] for k in nums}
    for k, (lo, hi) in P['ranges'].items():
        if not lo <= c[k] <= hi:
            return None
    if 'cap_tab' in F:
        c['cap_values'] = list(cave[F['cap_tab'] + 1:F['cap_tab'] + 8])
    else:                                              # v2 (published as v1.0.0): one cap for all stats
        c['cap_values'] = [c.pop('cap_value')] * 7
    if 'lvl_tab' in F:
        c['lvl_bonuses'] = list(cave[F['lvl_tab']:F['lvl_tab'] + 8])
    else:
        c['lvl_bonuses'] = [c.pop('lvl_bonus')] * 8
    for g in ('lvl', 'exp', 'wexp', 'sup', 'link'):
        c[g + '_on'] = state[g]
    own = [o for o in PW_OWNERS if state.get('pw_' + o)]       # patches before v5 have no personal-weapon groups
    c['pw_on'] = bool(own)
    c['pw_owners'] = own or list(PW_OWNERS)
    wide = [i for i in range(1, 8) if state[f'cap_stat{i}']]
    c['cap_on'] = state['cap_core']
    c['cap_stats'] = [i for i in range(1, 8) if cave[F['cap_mask']] >> i & 1]
    if c['cap_on']:
        if wide != c['cap_stats']:
            return None
    elif wide:
        return None
    else:
        c['cap_stats'] = c['cap_stats'] or PATCH['default']['cap_stats']
    try:
        return mod_norm(c)
    except ValueError:
        return None

def mod_decode(read):
    """read(addr, n) -> bytes of the (patched) code. Returns settings (current format; earlier versions of
    this patch are recognised too), 'none' if unmodded, or None if unknown."""
    for P in PATCHES:
        r = _decode(read, P)
        if r is not None:
            return r
    return None

def ips_reader(ips):
    """read() over a code.ips applied to unmodded bytes (hook originals from the template, zero cave)."""
    mem = {}
    for hooks in PATCH['hooks'].values():
        for a, _, orig in hooks:
            for k, b in enumerate(bytes.fromhex(orig)):
                mem[a + k] = b
    if ips[:5] != b'PATCH':
        raise ValueError('not an IPS file')
    p = 5
    while ips[p:p + 3] != b'EOF':
        off = int.from_bytes(ips[p:p + 3], 'big'); n = int.from_bytes(ips[p + 3:p + 5], 'big')
        if n == 0:
            raise ValueError('RLE records not expected')
        for k, b in enumerate(ips[p + 5:p + 5 + n]):
            mem[0x100000 + off + k] = b
        p += 5 + n
    return lambda a, n: bytes(mem.get(a + k, 0) for k in range(n))

class ModFiles:
    """code.ips in Azahar's mods folder; 'off' keeps it as code.ips.disabled."""
    SUB = os.path.join('load', 'mods', '000400000017A800', 'exefs')

    def __init__(self, settings):
        self.settings = settings

    def azahar_dir(self):
        return self.settings.get('azahar_dir') or os.path.join(os.environ.get('APPDATA', ''), 'Azahar')

    def paths(self):
        d = os.path.join(self.azahar_dir(), self.SUB)
        return d, os.path.join(d, 'code.ips'), os.path.join(d, 'code.ips.disabled'), os.path.join(d, 'code.ips.bak')

    def status(self):
        d, on, off, bak = self.paths()
        info = {'folder': self.azahar_dir(), 'folder_ok': os.path.isdir(self.azahar_dir()), 'file': on}
        for state, path in (('on', on), ('off', off)):
            if os.path.exists(path):
                try:
                    with open(path, 'rb') as f:
                        cfg = mod_decode(ips_reader(f.read()))
                except (OSError, ValueError):
                    cfg = None
                if cfg == 'none':
                    cfg = dict(PATCH['default'], **{k: False for k in ON_KEYS})
                info.update(state=state if cfg else state + '-custom', saved=cfg)
                return info
        info.update(state='none', saved=None)
        return info

    def save(self, cfg, enabled):
        if not os.path.isdir(self.azahar_dir()):
            raise ValueError(f'Azahar folder not found: {self.azahar_dir()}')
        d, on, off, bak = self.paths()
        os.makedirs(d, exist_ok=True)
        if enabled:
            data = mod_make_ips(cfg)
            for old in (on, off):
                if os.path.exists(old):
                    os.replace(old, bak); break          # keep the previous file as code.ips.bak
            tmp = on + '.tmp'
            with open(tmp, 'wb') as f:
                f.write(data)
            os.replace(tmp, on)
        else:
            if os.path.exists(on):
                if os.path.exists(off):
                    os.replace(off, bak)
                os.replace(on, off)
        return self.status()

class Settings(dict):
    """Small JSON settings file next to the editor (hotkey + mod folder)."""
    def __init__(self, path):
        super().__init__(); self.path = path
        try:
            with open(path, encoding='utf-8') as f:
                self.update(json.load(f))
        except (OSError, ValueError, TypeError):
            pass

    def save(self):
        if not self.path:
            return
        try:
            with open(self.path, 'w', encoding='utf-8') as f:
                json.dump(dict(self), f, indent=1)
        except OSError:
            pass

# ------------------------------------------------------------------ RPC
class RPCError(Exception):
    pass

class AzaharRPC:
    VERSION, HDR, MAXDATA = 2, 16, 32 * 1024
    READ, WRITE, PROCLIST, SETGETPROC = 1, 2, 3, 4

    def __init__(self, host='127.0.0.1', port=45987, timeout=0.5, retries=4):
        self.addr = (host, port); self.timeout = timeout; self.retries = retries
        self.lock = threading.Lock()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self.sock.settimeout(timeout)

    def request(self, ptype, payload):
        with self.lock:
            for _ in range(self.retries):
                rid = random.getrandbits(32)
                self.sock.sendto(struct.pack('<IIII', self.VERSION, rid, ptype, len(payload)) + payload, self.addr)
                deadline = time.monotonic() + self.timeout
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self.sock.settimeout(left)
                    try:
                        data, _ = self.sock.recvfrom(self.HDR + self.MAXDATA + 64)
                    except (socket.timeout, ConnectionResetError):
                        break
                    if len(data) < self.HDR:
                        continue
                    ver, did, dtype, size = struct.unpack('<IIII', data[:16])
                    if did != rid:
                        continue                      # stale reply from an earlier retry
                    if ver != self.VERSION or dtype != ptype:
                        raise RPCError('unexpected reply from Azahar')
                    return data[16:16 + size]
            raise RPCError('no answer from Azahar RPC (is Azahar running with the RPC server enabled?)')

    def read(self, addr, size):
        out = bytearray()
        while size > 0:
            n = min(size, self.MAXDATA)
            chunk = self.request(self.READ, struct.pack('<II', addr, n))
            if len(chunk) != n:
                raise RPCError(f'short read at {addr:#x}')
            out += chunk; addr += n; size -= n
        return bytes(out)

    def write(self, addr, data):
        step = self.MAXDATA - 8
        for i in range(0, len(data), step):
            part = data[i:i + step]
            self.request(self.WRITE, struct.pack('<II', addr + i, len(part)) + part)

    def processes(self):
        out, start = [], 0
        while True:
            r = self.request(self.PROCLIST, struct.pack('<II', start, 0x7FFFFFFF))
            if len(r) < 4:
                break
            n = struct.unpack('<I', r[:4])[0]
            if n == 0:
                break
            for i in range(n):
                pid, tid, name = struct.unpack('<IQ8s', r[4 + i * 20: 24 + i * 20])
                out.append((pid, tid, name.rstrip(b'\0').decode('ascii', 'replace')))
            start += n
        return out

    def select(self, pid):
        self.request(self.SETGETPROC, struct.pack('<II', 1, pid))

# ------------------------------------------------------------------ game model
def s8(b): return b - 256 if b >= 128 else b
def u32(b, o=0): return struct.unpack_from('<I', b, o)[0]

class Game:
    def __init__(self, rpc):
        self.rpc = rpc; self.pid = None; self.cache = {}
        self.wlock = threading.Lock()

    # -- connection
    def attach(self):
        for pid, tid, name in self.rpc.processes():
            if tid == TITLE_ID:
                if pid != self.pid:
                    self.rpc.select(pid); self.pid = pid; self.cache = {}
                return
        self.pid = None
        raise RPCError(f'{GAME_NAME} is not running in Azahar')

    def rd(self, a, n): return self.rpc.read(a, n)
    def r32(self, a): return u32(self.rd(a, 4))

    # -- writing: directly where Azahar allows it, otherwise through the patch's mailbox; always verified
    @staticmethod
    def direct_ok(a, n):
        return any(lo <= a and a + n <= hi for lo, hi in RPC_WRITABLE)

    def link_ready(self):
        mod = self.running_mod()
        if isinstance(mod, dict):
            return bool(mod.get('link_on'))
        if mod is None:                                  # an earlier version of this patch: check the link itself
            key = ('link', self.pid)
            if key not in self.cache:
                self.cache[key] = all(self.rd(a, len(h) // 2).hex() == h for a, h in PATCH['link_check'])
            return self.cache[key]
        return False

    def _mail(self, recs):
        t0 = time.monotonic()
        while self.r32(MAILBOX):                        # previous request still pending
            if time.monotonic() - t0 > 1.5:
                raise ValueError('the game is not picking up changes (is emulation paused?)')
            time.sleep(0.02)
        seq = (self.r32(MAILBOX + 4) + 1) & 0x7FFFFFFF or 1
        body = bytearray()
        for a, d in recs:
            body += struct.pack('<II', a, len(d)) + d + b'\0' * (-len(d) % 4)
        self.rpc.write(MAILBOX + 8, struct.pack('<I', len(recs)) + bytes(body))
        self.rpc.write(MAILBOX, struct.pack('<I', seq))          # request last
        t0 = time.monotonic()
        while self.r32(MAILBOX + 4) != seq:
            if time.monotonic() - t0 > 2.0:
                raise ValueError('the game did not apply the change in time (is emulation paused?)')
            time.sleep(0.02)

    def write_many(self, recs, verify=True):
        recs = [(int(a), bytes(d)) for a, d in recs if d]
        direct = [r for r in recs if self.direct_ok(r[0], len(r[1]))]
        mail = [r for r in recs if not self.direct_ok(r[0], len(r[1]))]
        for a, d in direct:
            self.rpc.write(a, d)
        if mail:
            if not self.link_ready():
                raise ValueError(LINK_MSG)
            batch, size = [], 0
            room = MAILBOX_END - MAILBOX - 12
            for a, d in mail:
                need = 8 + len(d) + (-len(d) % 4)
                if need > room:
                    raise ValueError('change too large for the editor link')
                if size + need > room or len(batch) >= 60:
                    self._mail(batch); batch, size = [], 0
                batch.append((a, d)); size += need
            if batch:
                self._mail(batch)
        if verify:
            for a, d in recs:
                if self.rd(a, len(d)) != d:
                    raise ValueError(f'the game did not take the change at {a:#x}' + ('' if mail or not direct else
                                     ' (Azahar refused the write)'))

    def write(self, a, d, verify=True):
        self.write_many([(a, d)], verify)

    def cstr(self, a):
        if not a:
            return ''
        if ('s', a) not in self.cache:
            raw = self.rd(a, 64).split(b'\0')[0]
            self.cache[('s', a)] = raw.decode('shift_jis', 'replace')
        return self.cache[('s', a)]

    def block(self, a, n):
        key = ('b', a, n)
        if key not in self.cache:
            self.cache[key] = self.rd(a, n)
        return self.cache[key]

    def person(self, a):
        b = self.block(a, 0x88)
        pid = self.cstr(u32(b, 8))
        return {'pid': pid, 'name': NAMES['pid'].get(pid, pid), 'base': [s8(x) for x in b[0x38:0x40]],
                'capmod': [s8(x) for x in b[0x48:0x50]], 'eternal': s8(b[0x86])}

    def job(self, a):
        b = self.block(a, 0x68)
        jid = self.cstr(u32(b, 8))
        return {'jid': jid, 'addr': a, 'name': NAMES['jid'].get(jid, jid), 'flags': struct.unpack_from('<Q', b, 0)[0],
                'base': [s8(x) for x in b[0x1c:0x24]], 'max': [s8(x) for x in b[0x34:0x3c]],
                'promo': struct.unpack_from('<H', b, 0x64)[0]}

    def boon(self, idx):
        base = self.cache.get('btab')
        if base is None:
            base = self.cache['btab'] = self.r32(BOON_PTR)
        b = self.block(base + idx * 0x40, 0x40)
        return {k: [s8(x) for x in b[o:o + 8]] for k, o in (('b1', 0xc), ('c1', 0x1c), ('b2', 0x24), ('c2', 0x34))}

    def child_cap(self, blk, i):           # mirrors 0x53c814
        b = self.rd(blk, 0x24)
        p0, p8, pc, p14, p1c, p20 = (u32(b, o) for o in (0, 8, 0xc, 0x14, 0x1c, 0x20))
        if not p0 or not p14:
            return 0
        a = self.boon(b[4])['c1'][i] + self.person(p0)['capmod'][i] + self.boon(b[5])['c2'][i]
        if p8 and pc:
            a += self.person(p8)['capmod'][i] + self.person(pc)['capmod'][i]
        r = self.boon(b[0x18])['c1'][i] + self.person(p14)['capmod'][i] + self.boon(b[0x19])['c2'][i]
        if p1c and p20:
            r += self.person(p1c)['capmod'][i] + self.person(p20)['capmod'][i]
        return a + r + (1 if i else 0)

    def jobinfo(self):
        """Runtime class constants: promoted-class mask, special class, Eternal Seal step."""
        key = ('ji', self.pid)
        if key not in self.cache:
            b = self.rd(JOBFLAG, 0x88)
            mask = struct.unpack_from('<Q', b, 0x80)[0] if u32(b, 0x20) & 1 else 0
            special = u32(b, 0x2c) if u32(b, 0x28) & 1 else 0
            step = self.r32(ETERNAL_STEP)
            self.cache[key] = (mask or 0x8, special, step if 0 < step < 100 else 5)
        return self.cache[key]

    def maxlv(self, job, eternal):
        mask, special, step = self.jobinfo()
        if special and job['addr'] == special:
            base = 101
        else:
            base = 20 if (job['flags'] & mask) or job['promo'] else 40
        if base > 20 or job['flags'] & mask:                # mirrors ClampExpGain 0x52dd9c
            base += eternal * step
        return base

    def running_mod(self):
        """Settings of the patch inside the running game: dict, 'none' (unmodded) or None (unknown patch)."""
        key = ('mod', self.pid)
        hit = self.cache.get(key)
        if hit and time.monotonic() - hit[0] < 5:
            return hit[1]
        cfg = mod_decode(self.rd)
        self.cache[key] = (time.monotonic(), cfg)
        return cfg

    def pw_unlocked(self):
        """Owners whose weapons the running game lets anyone use (read from the code itself)."""
        key = ('pw', self.pid)
        hit = self.cache.get(key)
        if hit and time.monotonic() - hit[0] < 5:
            return hit[1]
        lo = min(PW_SITES.values()); raw = self.rd(lo, max(PW_SITES.values()) + 4 - lo)
        own = [o for o in PW_OWNERS if raw[PW_SITES[o] - lo + 3] == 0xEA]
        self.cache[key] = (time.monotonic(), own)
        return own

    def offered(self, idx):
        return bool(ITEMS[idx][3]) or PW_ITEMS.get(idx) in self.pw_unlocked()

    def env(self):
        mod = self.running_mod()
        if isinstance(mod, dict):
            wide = frozenset(mod['cap_stats']) if mod['cap_on'] else frozenset()
            return wide, {i: mod['cap_values'][i - 1] for i in range(1, 8)}
        wide = set()                                   # unknown patch: detect from the getters themselves
        if mod is None:
            for i, a in GAIN_LOAD.items():
                off = 0xc8 + i
                if self.r32(a) != (0xE1D510D0 | ((off >> 4) << 8) | (off & 0xF)):
                    wide.add(i)
        return frozenset(wide), {i: 200 for i in range(1, 8)}   # earlier patch versions: 200 for all

    def unit(self, addr, raw, wide, caps=None):
        P, J, F = u32(raw, 0x9c), u32(raw, 0xa0), u32(raw, 0xa4)
        force = self.rd(F + 8, 1)[0] if F else None
        per, job = self.person(P), self.job(J)
        mine = force in YOUR_FORCES
        flags = struct.unpack_from('<Q', raw, 8)[0]
        b0, b4 = u32(raw, 0xb0), u32(raw, 0xb4)
        stats = []
        for i in range(8):
            g = raw[0xc8 + i]
            gain = (g - 256 if g >= 0xE0 else g) if (mine and i in wide) else s8(g)
            base = per['base'][i] + job['base'][i]
            cap = job['max'][i] + per['capmod'][i] + s8(raw[0xd0 + i])
            if b0:                                     # Corrin's boon/bane (mirrors 0x53b63c / 0x53b6a4)
                bt = self.block(b0 + 0x1a, 2)
                base += self.boon(bt[0])['b1'][i] + self.boon(bt[1])['b2'][i]
                cap += self.boon(bt[0])['c1'][i] + self.boon(bt[1])['c2'][i]
            if b4:
                cap += self.child_cap(b4, i)
            if flags & 0x40000000:
                base -= s8(raw[0xe0 + i])
            cap = max(0, min(cap, 99))
            if mine and i in wide:
                cap = (caps or {}).get(i, 200)
            val = max(0, min(base + gain, cap))
            stats.append({'name': STAT_NAMES[i], 'value': val, 'base': base, 'gain': gain, 'cap': cap})
        inv = []
        for k in range(5):
            idx, fl = struct.unpack_from('<HH', raw, 0x108 + 4 * k)
            if not idx:
                continue
            it = ITEMS[idx] if idx < len(ITEMS) else ['?', 20, 0, 0]
            forged = bool(fl & 0x7f)
            fi = forge_info(idx, fl)
            lv = fi['level'] if fi else 0
            inv.append({'k': k, 'idx': idx, 'name': it[0] + (f' +{lv}' if lv else '') + (' (named)' if forged else ''),
                        'uses': 0 if fi else (fl >> 8) & 0x3f, 'forge': fi,
                        'max': it[2], 'equipped': bool(fl & 0x4000), 'drop': bool(fl & 0x8000), 'forged': forged, 'flags': fl})
        index = raw[0xf0]
        mlv = self.maxlv(job, raw[0x130])
        return {'slot': index, 'addr': addr, 'person': P, 'force': force, 'mine': mine, 'name': per['name'], 'pid': per['pid'],
                'items': inv, 'class': job['name'], 'level': raw[0xf1], 'maxlv': mlv, 'exp': raw[0xf2],
                'hp': s8(raw[0xf3]), 'maxhp': stats[0]['value'], 'stats': stats,
                'wexp': list(raw[0xe8:0xf0]), 'where': {0: 'on the map', 3: 'army', 4: 'fallen'}.get(force, '')}

    def pool(self):
        b = self.rd(UNIT_PTR, 8)
        return u32(b, 0), u32(b, 4)

    def your_units(self, pool, forces):
        """Walk the game's own lists for forces 0, 3, 4 (first unit at force+0, next at unit+0x14)."""
        out, seen = [], set()
        fb = self.rd(forces, 12 * 10)
        end = pool + UNIT_SIZE * UNIT_COUNT
        for f in YOUR_FORCES:
            a = u32(fb, 12 * f)
            while a and a not in seen and pool <= a < end and (a - pool) % UNIT_SIZE == 0 and len(seen) < UNIT_COUNT:
                seen.add(a); out.append(a)
                a = u32(self.rd(a + 0x14, 4))
        return out

    def state(self):
        self.attach()
        pool, forces = self.pool()
        game = self.r32(GAME_PTR)
        if not pool or not forces or not game:
            return {'connected': True, 'ingame': False}
        wide, caps = self.env()
        raw = self.rd(pool, UNIT_SIZE * UNIT_COUNT)
        units = []
        for a in self.your_units(pool, forces):
            r = raw[a - pool:a - pool + UNIT_SIZE]
            if not u32(r, 0x9c) or not u32(r, 0xa0):
                continue
            try:
                u = self.unit(a, r, wide, caps)
            except RPCError:
                raise
            except Exception:
                continue
            if u['mine']:
                units.append(u)
        gold = self.r32(game + GOLD_OFF)
        can = self.link_ready() or (self.direct_ok(pool, UNIT_SIZE * UNIT_COUNT) and self.direct_ok(game, 0x40))
        pw = self.pw_unlocked()
        return {'convoy': self.convoy(), 'castle': self.castle(), 'pw_items': sorted(i for i, o in PW_ITEMS.items() if o in pw),
                'pw': [PW_NAMES[o] for o in pw], 'connected': True, 'ingame': True, 'gold': gold, 'units': units,
                'patched': bool(wide), 'wide': [f'{STAT_NAMES[i]} {caps[i]}' for i in sorted(wide)],
                'can_edit': bool(can), 'link_msg': '' if can else LINK_MSG, 'pool': pool}

    # -- edits (each re-reads the unit first and refuses if it changed)
    def _fresh(self, addr, person):
        pool, forces = self.pool()
        addr = int(addr)
        if not pool or not pool <= addr < pool + UNIT_SIZE * UNIT_COUNT or (addr - pool) % UNIT_SIZE:
            raise ValueError('that unit is not available; refresh and try again')
        raw = self.rd(addr, UNIT_SIZE)
        if u32(raw, 0x9c) != int(person):
            raise ValueError('that unit changed in the game; refresh and try again')
        wide, caps = self.env()
        u = self.unit(addr, raw, wide, caps)
        if not u['mine']:
            raise ValueError('only your own units can be edited')
        return addr, raw, u

    def edit(self, addr, person, field, value, stat=None):
        value = int(value)
        with self.wlock:
            self.attach()
            a, raw, u = self._fresh(addr, person)
            if field == 'stat':
                i = int(stat); st = u['stats'][i]
                wide = self.env()[0]
                lo = 1 if i == 0 else 0
                value = max(lo, min(value, st['cap']))
                gain = value - st['base']
                lo_g, hi_g = (-32, 223) if i in wide else (-128, 127)
                if not lo_g <= gain <= hi_g:
                    raise ValueError(f'{STAT_NAMES[i]} {value} cannot be stored for this unit')
                recs = [(a + 0xc8 + i, bytes([gain & 0xFF]))]
                if i == 0 and u['hp'] > value:
                    recs.append((a + 0xf3, bytes([value])))
                self.write_many(recs)
            elif field == 'level':
                value = max(1, min(value, u['maxlv']))
                recs = [(a + 0xf1, bytes([value]))]
                if value >= u['maxlv']:
                    recs.append((a + 0xf2, b'\0'))
                self.write_many(recs)
            elif field == 'exp':
                value = 0 if u['level'] >= u['maxlv'] else max(0, min(value, 99))
                self.write(a + 0xf2, bytes([value]))
            elif field == 'hp':
                value = max(1, min(value, u['maxhp'], 127))
                self.write(a + 0xf3, bytes([value]))
            else:
                raise ValueError('unknown field')
            _, _, after = self._fresh(addr, person)
            return after

    # -- convoy: 500 stacks of {u16 item, u16 flags (uses << 8), s32 count <= 250}
    def convoy(self):
        base = self.r32(CONVOY_PTR)
        if not base:
            return None
        raw = self.rd(base, 8 * CONVOY_SLOTS)
        out = []
        for s in range(CONVOY_SLOTS):
            idx, fl, n = struct.unpack_from('<HHi', raw, 8 * s)
            if idx and n > 0 and idx < len(ITEMS):
                fi = forge_info(idx, fl)
                out.append({'s': s, 'idx': idx, 'uses': 0 if fi else (fl >> 8) & 0x3f, 'forged': bool(fl & 0x7f), 'n': n, 'forge': fi})
        return out

    def set_convoy(self, s, idx, value, add=False):
        """Set stack s (item idx) to value copies; s < 0 with add=True adds new full copies like the game does."""
        s, idx, value = int(s), int(idx), int(value)
        with self.wlock:
            self.attach()
            base = self.r32(CONVOY_PTR)
            if not base or not 0 < idx < len(ITEMS):
                raise ValueError('convoy not available or unknown item')
            raw = self.rd(base, 8 * CONVOY_SLOTS)
            slots = [struct.unpack_from('<HHi', raw, 8 * k) for k in range(CONVOY_SLOTS)]
            if add:
                if not self.offered(idx):
                    raise ValueError(f'{ITEMS[idx][0]} cannot be added by the editor')
                fl = ITEMS[idx][2] << 8
                hit = next((k for k, (i, f, n) in enumerate(slots) if i == idx and (f & ~0xC000) == fl and n > 0), None)
                if hit is None:
                    hit = next((k for k, (i, f, n) in enumerate(slots) if i == 0), None)
                    if hit is None:
                        raise ValueError('the convoy is full')
                    cur = 0
                else:
                    cur = slots[hit][2]
                n = max(0, min(cur + value, CONVOY_MAX))
                self.write(base + 8 * hit, struct.pack('<HHi', idx, fl, n))
                return n
            if not 0 <= s < CONVOY_SLOTS or slots[s][0] != idx or slots[s][2] <= 0:
                raise ValueError('that convoy entry changed; refresh and try again')
            if slots[s][1] & 0x7f:
                raise ValueError('forged weapons are left alone')
            value = max(0, min(value, CONVOY_MAX))
            if value == 0:
                self.write(base + 8 * s, struct.pack('<HHi', 0, 0, 0))
            else:
                self.write(base + 8 * s + 4, struct.pack('<i', value))
            return value

    # -- My Castle resources: one byte per food / ore (0..99) plus a "seen" bit each, like the game's own add
    def _castle(self):
        """-> (castle address, {kind: (count array, seen-bits address, n)}) or None if the game has none loaded."""
        try:
            mgr = self.r32(CASTLE_MGR)
            holder = mgr and self.r32(mgr + 8)
            castle = holder and self.r32(holder)
            if not castle or castle & 3:
                return None
            raw = self.rd(castle + 0xD4, 12)
            out = {}
            for kind, (arr_off, seen_off, tab, names) in CASTLE_KINDS.items():
                arr = u32(raw, arr_off - 0xD4)
                data = self.r32(tab + 4)
                if not arr or not data or self.r32(data) != len(names):
                    return None
                out[kind] = (arr, castle + seen_off, len(names))
            return castle, out
        except RPCError:
            raise
        except Exception:
            return None

    def castle(self):
        c = self._castle()
        if not c:
            return None
        castle, kinds = c
        res = {}
        for kind, (arr, seen, n) in kinds.items():
            counts = self.rd(arr, n); bits = int.from_bytes(self.rd(seen, 2), 'little')
            res[kind] = [{'i': i, 'name': nm, 'what': what, 'side': side, 'n': counts[i], 'seen': bool(bits >> i & 1)}
                         for i, (nm, what, side) in enumerate(CASTLE_KINDS[kind][3])]
        return res

    def set_castle(self, kind, i, value):
        if kind not in CASTLE_KINDS:
            raise ValueError('unknown castle resource')
        i, value = int(i), max(0, min(int(value), CASTLE_MAX))
        with self.wlock:
            self.attach()
            c = self._castle()
            if not c:
                raise ValueError('My Castle resources are not available right now')
            arr, seen, n = c[1][kind]
            if not 0 <= i < n:
                raise ValueError('unknown castle resource')
            recs = [(arr + i, bytes([value]))]
            if value:                                  # the game marks a resource as seen whenever it's added
                b = self.rd(seen + (i >> 3), 1)[0]
                if not b >> (i & 7) & 1:
                    recs.append((seen + (i >> 3), bytes([b | 1 << (i & 7)])))
            self.write_many(recs)
            return self.rd(arr + i, 1)[0]

    # -- unit inventory: 5 slots x (u16 item, u16 flags: uses<<8 | 0x4000 equipped | 0x8000 drop | 0x7f forge)
    def set_item(self, addr, person, k, idx, uses):
        k, idx, uses = int(k), int(idx), int(uses)
        with self.wlock:
            self.attach()
            a, raw, u = self._fresh(addr, person)
            slots = [list(struct.unpack_from('<HH', raw, 0x108 + 4 * j)) for j in range(5)]
            filled = [x for x in slots if x[0]]
            if not 0 <= k < 5:
                raise ValueError('bad slot')
            if idx == 0:                                   # remove
                if k >= len(filled):
                    raise ValueError('that slot is already empty')
                if filled[k][1] & 0x4000:
                    raise ValueError('unequip it in the game first')
                if filled[k][1] & 0x7f:
                    raise ValueError('forged weapons are left alone')
                del filled[k]
            else:
                if not 0 < idx < len(ITEMS):
                    raise ValueError('unknown item')
                mx = ITEMS[idx][2]
                uses = 0 if mx == 0 else max(1, min(uses, mx, 63))
                if k < len(filled) and filled[k][0] == idx:   # same item: change uses only, keep other flags
                    if filled[k][1] & 0x7f:
                        raise ValueError('forged weapons are left alone')
                    if mx:                                     # weapons keep bits 8..13 (their forge level)
                        filled[k][1] = (filled[k][1] & ~0x3F00) | (uses << 8)
                else:
                    if not self.offered(idx):
                        raise ValueError(f'{ITEMS[idx][0]} cannot be added by the editor')
                    if k < len(filled):
                        if filled[k][1] & 0x4000:
                            raise ValueError('unequip it in the game first')
                        if filled[k][1] & 0x7f:
                            raise ValueError('forged weapons are left alone')
                        filled[k] = [idx, uses << 8]
                    else:
                        if len(filled) >= 5:
                            raise ValueError('inventory is full')
                        filled.append([idx, uses << 8])
            filled += [[0, 0]] * (5 - len(filled))
            self.write(a + 0x108, b''.join(struct.pack('<HH', *x) for x in filled))
            _, _, after = self._fresh(addr, person)
            return after

    # -- forging: set a weapon's forge level (0..7) like the smithy does (only bits 8..13 change)
    def _forge_flags(self, idx, fl, level):
        level = int(level)
        fi = forge_info(idx, fl)
        if not fi or idx not in FORGE_ITEMS:
            raise ValueError(f'{ITEMS[idx][0] if 0 < idx < len(ITEMS) else "this item"} cannot be forged in the game')
        if fl & 0x80:
            raise ValueError('the game has switched forging off for this weapon')
        if fl & 0x7F:
            raise ValueError('named / special forged weapons are left alone')
        if not 0 <= level <= FORGE_MAX:
            raise ValueError(f'forge level must be 0-{FORGE_MAX}')
        return (fl & ~0x3F00) | (level << 8)

    def set_forge(self, addr, person, k, level):
        k = int(k)
        with self.wlock:
            self.attach()
            a, raw, u = self._fresh(addr, person)
            if not 0 <= k < 5:
                raise ValueError('bad slot')
            idx, fl = struct.unpack_from('<HH', raw, 0x108 + 4 * k)
            if not idx:
                raise ValueError('that slot is empty')
            self.write(a + 0x108 + 4 * k + 2, struct.pack('<H', self._forge_flags(idx, fl, level)))
            _, _, after = self._fresh(addr, person)
            return after

    def set_convoy_forge(self, s, idx, level):
        s, idx = int(s), int(idx)
        with self.wlock:
            self.attach()
            base = self.r32(CONVOY_PTR)
            if not base or not 0 <= s < CONVOY_SLOTS:
                raise ValueError('convoy not available')
            raw = self.rd(base, 8 * CONVOY_SLOTS)
            i, fl, n = struct.unpack_from('<HHi', raw, 8 * s)
            if i != idx or n <= 0:
                raise ValueError('that convoy entry changed; refresh and try again')
            new = self._forge_flags(idx, fl, level)
            for k in range(CONVOY_SLOTS):                  # the game keeps one stack per item + flags
                i2, f2, n2 = struct.unpack_from('<HHi', raw, 8 * k)
                if k != s and i2 == idx and n2 > 0 and (f2 & ~0xC000) == (new & ~0xC000):
                    raise ValueError(f'there is already a {ITEMS[idx][0]} +{int(level)} stack in the convoy')
            self.write(base + 8 * s + 2, struct.pack('<H', new))
            return (struct.unpack_from('<H', self.rd(base + 8 * s + 2, 2))[0] >> 8) & 0x3F

    # -- refresh (like Sing): clear "has acted" (+ moved distance) on the unit under the cursor and its partner
    def refresh_at_cursor(self):
        with self.wlock:
            self.attach()
            cur, mp = self.r32(CURSOR_PTR), self.r32(MAP_PTR)
            if not cur or not mp:
                return {'ok': False, 'error': 'not on a map'}
            fx, fy = struct.unpack('<2f', self.rd(cur + 0x18, 8))
            if fx != fx or fy != fy:
                return {'ok': False, 'error': 'not on a map'}
            x, y = int(fx), int(fy)                       # same truncation as the game (vcvt.s32.f32)
            if not (0 <= x < 32 and 0 <= y < 32):
                return {'ok': False, 'error': 'cursor off the map'}
            idx = self.rd(mp + 8 + ((y << 5) | x), 1)[0]
            if not idx:
                return {'ok': False, 'error': 'no unit under the cursor', 'x': x, 'y': y}
            pool, _ = self.pool()
            ua = pool + (idx - 1) * UNIT_SIZE
            raw = self.rd(ua, UNIT_SIZE)
            fp = u32(raw, 0xa4)
            if not fp or self.rd(fp + 8, 1)[0] != 0:      # only your units on the map
                return {'ok': False, 'error': 'not your unit', 'x': x, 'y': y}
            targets = [(ua, raw)]
            st = u32(raw, 8)
            partner = u32(raw, 0xa8)
            if partner and st & (PAIR_LEAD | PAIR_CHILD) and pool <= partner < pool + UNIT_SIZE * UNIT_COUNT:
                targets.append((partner, self.rd(partner, UNIT_SIZE)))
            done, recs = [], []
            for a, r in targets:
                if u32(r, 8) & ACTED:
                    b8 = self.rd(a + 8, 1)[0]                # re-read right before writing; only the low byte
                    recs += [(a + 8, bytes([b8 & ~ACTED & 0xFF])), (a + 0x12d, b'\0')]
                    done.append(self.person(u32(r, 0x9c))['name'])
            if recs:
                try:
                    self.write_many(recs, verify=False)
                except ValueError as e:
                    return {'ok': False, 'error': str(e), 'x': x, 'y': y}
                if any(self.rd(a + 8, 1)[0] & ACTED for a, _ in targets):
                    return {'ok': False, 'error': 'the game did not take the refresh', 'x': x, 'y': y}
            names = [self.person(u32(r, 0x9c))['name'] for _, r in targets]
            if not done:
                return {'ok': False, 'error': f'{" & ".join(names)} {"have" if len(names) > 1 else "has"} not acted yet', 'x': x, 'y': y}
            return {'ok': True, 'refreshed': done, 'x': x, 'y': y}

    def set_gold(self, value):
        value = max(0, min(int(value), GOLD_MAX))
        with self.wlock:
            self.attach()
            game = self.r32(GAME_PTR)
            if not game:
                raise ValueError('no game loaded')
            self.write(game + GOLD_OFF, struct.pack('<I', value))
            return self.r32(game + GOLD_OFF)

# ------------------------------------------------------------------ right-stick refresh
class Hotkey:
    """Right-stick click (R3) gives another turn to the unit under the cursor.

    Sources, any of which triggers on a fresh press:
      * XInput controllers: right-stick click.
      * Other controllers (Windows joystick API): a button you teach it with "Learn button".
      * Keyboard: F1 (Azahar does not use F1).
    """
    R3 = 0x0080
    VK_KEY, KEY_NAME = 0x70, 'F1'

    def __init__(self, game, settings=None):
        self.game = game; self.last = None; self.pressed = False
        self.learning = False; self.status = 'controller support unavailable'
        if settings is None or isinstance(settings, str):
            settings = Settings(settings)
        self.settings = settings
        self.enabled = bool(settings.get('enabled', True))
        self.joy_button = settings.get('joy_button')        # winmm button index (0-31) or None
        self.xinput = self.user32 = self.winmm = None
        self.joy_ids, self.joy_scan, self.prev_joy = [], 0.0, set()
        try:
            import ctypes
            for dll in ('xinput1_4', 'xinput1_3', 'xinput9_1_0'):
                try:
                    self.xinput = getattr(ctypes.windll, dll); break
                except (OSError, AttributeError):
                    continue
            self.user32 = ctypes.windll.user32
            self.winmm = ctypes.windll.winmm
        except (ImportError, AttributeError, OSError):
            pass

    def save(self):
        self.settings['enabled'] = self.enabled; self.settings['joy_button'] = self.joy_button
        self.settings.save()

    def _xinput(self):
        import ctypes
        class GP(ctypes.Structure):
            _fields_ = [('buttons', ctypes.c_ushort), ('lt', ctypes.c_ubyte), ('rt', ctypes.c_ubyte),
                        ('lx', ctypes.c_short), ('ly', ctypes.c_short), ('rx', ctypes.c_short), ('ry', ctypes.c_short)]
        class ST(ctypes.Structure):
            _fields_ = [('packet', ctypes.c_uint), ('pad', GP)]
        pads, down = 0, False
        for i in range(4):
            st = ST()
            if self.xinput.XInputGetState(i, ctypes.byref(st)) == 0:
                pads += 1
                down = down or bool(st.pad.buttons & self.R3)
        return pads, down

    def _joysticks(self):
        """Returns (count, set of pressed button indexes) from the Windows joystick API."""
        import ctypes
        class JI(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint) for n in ('size', 'flags', 'x', 'y', 'z', 'r', 'u', 'v',
                                                     'buttons', 'nbuttons', 'pov', 'res1', 'res2')]
        now = time.monotonic()
        if now - self.joy_scan > 3:                       # rescan for plugged-in pads every few seconds
            self.joy_scan = now; ids = []
            for i in range(min(16, self.winmm.joyGetNumDevs())):
                ji = JI(); ji.size = ctypes.sizeof(JI); ji.flags = 0xFF
                if self.winmm.joyGetPosEx(i, ctypes.byref(ji)) == 0:
                    ids.append(i)
            self.joy_ids = ids
        pressed = set()
        for i in self.joy_ids:
            ji = JI(); ji.size = ctypes.sizeof(JI); ji.flags = 0xFF
            if self.winmm.joyGetPosEx(i, ctypes.byref(ji)) == 0:
                pressed |= {b for b in range(32) if ji.buttons >> b & 1}
        return len(self.joy_ids), pressed

    def poll(self):
        down, parts = False, []
        if self.xinput:
            pads, d = self._xinput(); down |= d
            if pads:
                parts.append(f'{pads} XInput controller(s): right-stick click')
        joy_pressed = set()
        if self.winmm:
            n, joy_pressed = self._joysticks()
            if self.learning and joy_pressed - self.prev_joy:
                self.joy_button = min(joy_pressed - self.prev_joy); self.learning = False; self.save()
                print(f'Learned controller button {self.joy_button + 1}')
            elif self.joy_button is not None and self.joy_button in joy_pressed:
                down = True
            if n:
                parts.append(f'{n} other controller(s): ' + (f'button {self.joy_button + 1}' if self.joy_button is not None else 'no button learned yet'))
        self.prev_joy = joy_pressed
        if self.user32 and self.user32.GetAsyncKeyState(self.VK_KEY) & 0x8000:
            down = True
        self.status = ('; '.join(parts) or 'no controller found') + f'; keyboard: {self.KEY_NAME}'
        return down and not self.learning

    def fire(self):
        try:
            r = self.game.refresh_at_cursor()
        except (RPCError, OSError) as e:
            r = {'ok': False, 'error': str(e)}
        r['time'] = time.strftime('%H:%M:%S')
        self.last = r
        msg = ('Refreshed ' + ' & '.join(r['refreshed'])) if r.get('ok') else ('Refresh: ' + r.get('error', '?'))
        print(f"[{r['time']}] {msg}")
        return r

    def run(self):
        if not (self.xinput or self.user32 or self.winmm):
            return
        while True:
            try:
                down = self.poll()
            except Exception as e:
                self.status = f'controller error: {e}'; down = False
            if down and not self.pressed and self.enabled:
                self.fire()
            self.pressed = down
            time.sleep(0.03)

# ------------------------------------------------------------------ web
PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FE14 Live Editor</title>
<style>
:root{--bg:#f2f0f4;--panel:#fcfbfd;--ink:#24212b;--muted:#6f6880;--line:#dedae6;--accent:#5b3f8c;--accent-ink:#fff;--good:#2e7d4f;--bad:#b23b2e;--bar:#8f6fc4;--barbg:#e9e4f1;--sel:#ece6f5}
@media (prefers-color-scheme:dark){:root{--bg:#141219;--panel:#1d1a24;--ink:#ebe7f2;--muted:#a49cb5;--line:#353042;--accent:#a98ae0;--accent-ink:#17121f;--good:#6cc58f;--bad:#ef7b6d;--bar:#9a7dd0;--barbg:#2a2533;--sel:#2a2338}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.4 system-ui,-apple-system,"Segoe UI",sans-serif}
header{display:flex;flex-wrap:wrap;gap:12px;align-items:center;padding:12px 18px;border-bottom:1px solid var(--line);background:var(--panel);position:sticky;top:0;z-index:2}
h1{font-size:17px;margin:0 12px 0 0;letter-spacing:.02em}
.dot{width:10px;height:10px;border-radius:50%;background:var(--bad);display:inline-block;margin-right:6px}.dot.on{background:var(--good)}
#status{color:var(--muted);font-size:13px;min-width:180px}
.gold{display:flex;align-items:center;gap:6px;margin-left:auto}
input[type=number]{width:84px;padding:5px 6px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink);font:inherit;font-variant-numeric:tabular-nums}
input[type=number]:disabled{opacity:.75}
button{font:inherit;padding:5px 10px;border-radius:6px;border:1px solid var(--line);background:var(--bg);color:var(--ink);cursor:pointer}
button.primary{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
button:disabled{opacity:.45;cursor:default}
label.lock{display:flex;gap:6px;align-items:center;font-size:14px;cursor:pointer;user-select:none}
main{display:grid;grid-template-columns:280px minmax(0,1fr);gap:16px;padding:16px 18px;max-width:1100px}
@media (max-width:760px){main{grid-template-columns:minmax(0,1fr);padding:12px}header{padding:10px 12px}.gold{margin-left:0}td.btns{width:auto}.bar{min-width:40px}}
.list{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.list input{width:100%;border:0;border-bottom:1px solid var(--line);padding:9px 12px;background:transparent;color:var(--ink);font:inherit}
.list ul{list-style:none;margin:0;padding:0;max-height:70vh;overflow:auto}
.list li{padding:8px 12px;border-bottom:1px solid var(--line);cursor:pointer;display:flex;justify-content:space-between;gap:8px}
.list li:hover{background:var(--sel)}.list li.sel{background:var(--sel);box-shadow:inset 3px 0 var(--accent)}
.list small{color:var(--muted)}
.card{overflow-x:auto;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px 18px;min-height:200px}
.card h2{margin:0;font-size:20px}.sub{color:var(--muted);margin:2px 0 14px}
.row{display:flex;flex-wrap:wrap;gap:18px;margin-bottom:14px}
.field{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted)}
.field span.v{color:var(--ink)}
table{border-collapse:collapse;width:100%}td{padding:5px 6px;border-top:1px solid var(--line);vertical-align:middle}
td.n{width:48px;font-weight:600}td.cap{color:var(--muted);width:76px;white-space:nowrap;font-variant-numeric:tabular-nums}td.btns{width:120px;white-space:nowrap}
.bar{height:8px;background:var(--barbg);border-radius:4px;overflow:hidden;min-width:80px}.bar i{display:block;height:100%;background:var(--bar)}
.btns button{padding:3px 8px}
.note{color:var(--muted);font-size:13px;margin-top:12px}
#toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:var(--ink);color:var(--bg);padding:8px 14px;border-radius:8px;font-size:14px;opacity:0;transition:opacity .2s;pointer-events:none;max-width:90vw}
#toast.show{opacity:1}#toast.err{background:var(--bad);color:#fff}
.empty{color:var(--muted);padding:30px;text-align:center}
h3{font-size:15px;margin:18px 0 6px}
select{font:inherit;padding:5px 6px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink);max-width:100%}
select:disabled{opacity:.75}
.tag{font-size:12px;color:var(--muted);border:1px solid var(--line);border-radius:4px;padding:0 5px;margin-left:6px}
.tabs{display:flex;gap:0;border-bottom:1px solid var(--line)}
.tabs button{flex:1;border:0;border-radius:0;background:transparent;padding:9px;color:var(--muted)}
.tabs button.on{color:var(--ink);box-shadow:inset 0 -2px var(--accent);font-weight:600}
.types{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 10px}
.types button.on{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
td.iname{min-width:180px}.hint{color:var(--muted);font-size:13px}
.kt td.iname{width:58%}.addrow{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:12px}
.mod{display:grid;grid-template-columns:auto 1fr;gap:10px 14px;align-items:center;margin:12px 0}
.mod .sw{display:flex;align-items:center;gap:8px;font-weight:600;white-space:nowrap}
.mod .opt{display:flex;flex-wrap:wrap;gap:8px;align-items:center;color:var(--muted)}
.mod .opt.off{opacity:.45}
.chk{display:inline-flex;gap:4px;align-items:center;color:var(--ink)}
.banner{border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin:10px 0;font-size:14px}
.master{display:flex;align-items:center;gap:10px;font-size:16px;font-weight:600}
</style></head><body>
<header>
  <h1>FE14 Live Editor</h1>
  <span id="status"><span class="dot" id="dot"></span><span id="stxt">Connecting…</span></span>
  <label class="lock"><input type="checkbox" id="lock"> Allow editing</label>
  <label class="lock" id="hkwrap"><input type="checkbox" id="hk" checked> Right-stick refresh</label>
  <span id="hkst" class="hint"></span>
  <button id="hklearn" title="For controllers Windows doesn't treat as Xbox pads: click, then press the button you want">Learn button</button>
  <div class="gold">Gold <input type="number" id="gold" min="0" max="999999" disabled><button id="goldset" class="primary" disabled>Set</button></div>
  <button id="refresh">Refresh</button>
</header>
<main>
  <div class="list"><div class="tabs"><button id="tabU" class="on">Units</button><button id="tabC">Convoy</button><button id="tabK">Castle</button><button id="tabM">Mod</button></div><input id="filter" placeholder="Filter units…"><ul id="units"></ul></div>
  <div class="card" id="card"><div class="empty">Select a unit.</div></div>
</main>
<div id="toast"></div>
<script>
const $=s=>document.querySelector(s);let S=null,sel=null,busy=false,editing=false,view='units',ctype=0,IT=null,TY=[];
const CTABS=[[0,1],[2,3],[4,5],[6,7],[8,9],[10,11],[12,13],[14,15],[20]];
fetch('/api/items').then(r=>r.json()).then(j=>{IT=j.items;TY=j.types;render()});
function toast(m,err){const t=$('#toast');t.textContent=m;t.className='show'+(err?' err':'');clearTimeout(t._h);t._h=setTimeout(()=>t.className='',2600)}
async function post(url,body){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-FE14':'1'},body:JSON.stringify(body)});return r.json()}
async function load(force){
  if(busy&&!force)return; if(!force&&document.activeElement&&(document.activeElement.type==='number'||document.activeElement.tagName==='SELECT'))return;
  try{S=await (await fetch('/api/state')).json()}catch(e){S={connected:false,error:'editor program not reachable'}}
  render()}
const same_u=(a,b)=>a&&b&&a.addr===b.addr&&a.person===b.person;
function render(){if(!S&&view!=='mod')return;if(!S)S={connected:false};
  const on=S.connected&&S.ingame;$('#dot').className='dot'+(on?' on':'');
  $('#stxt').textContent=!S.connected?(S.error||'Not connected'):!S.ingame?'Connected — load a save in the game':`Connected · ${S.units.length} units${S.patched?' · cap mod active ('+S.wide.join(', ')+')':''}${S.can_edit?'':' · view only (editor link not loaded)'}`;
  const g=$('#gold');if(on&&document.activeElement!==g)g.value=S.gold;g.disabled=!on||!editing;$('#goldset').disabled=!on||!editing;
  $('#tabU').className=view==='units'?'on':'';$('#tabC').className=view==='convoy'?'on':'';$('#tabK').className=view==='castle'?'on':'';$('#tabM').className=view==='mod'?'on':'';
  if(view==='mod'){$('#filter').style.display='none';$('#units').innerHTML='<li class="hint" style="cursor:default">Patch settings are on the right. They take effect when the game restarts.</li>';if(!MODEDIT)$('#card').innerHTML=modView();wireMod();return}
  $('#filter').style.display=view==='units'?'':'none';
  if(view==='convoy'){$('#units').innerHTML='<li class="hint" style="cursor:default">Convoy items are listed on the right, by weapon type.</li>';$('#card').innerHTML=on&&IT?convoyView():'<div class="empty">'+(on?'Loading items…':'Waiting for the game…')+'</div>';if(on&&IT)wireConvoy();return}
  if(view==='castle'){$('#units').innerHTML='<li class="hint" style="cursor:default">My Castle foods and ores are on the right.</li>';$('#card').innerHTML=on?castleView():'<div class="empty">Waiting for the game…</div>';if(on)wireCastle();return}
  const f=$('#filter').value.toLowerCase(),ul=$('#units');ul.innerHTML='';
  (on?S.units:[]).filter(u=>(u.name+' '+u.class).toLowerCase().includes(f)).forEach(u=>{
    const li=document.createElement('li');if(same_u(sel,u))li.className='sel';
    li.innerHTML=`<span>${esc(u.name)}<br><small>${esc(u.class)}${u.force?' · '+esc(u.where):''}</small></span><small>Lv ${u.level}</small>`;
    li.onclick=()=>{sel={addr:u.addr,person:u.person};render()};ul.appendChild(li)});
  const u=on&&sel&&S.units.find(x=>same_u(sel,x));
  $('#card').innerHTML=u?card(u):'<div class="empty">'+(on?'Select a unit.':'Waiting for the game…')+'</div>';
  if(u)wire(u)}
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function card(u){const d=editing?'':'disabled';
  const atMax=u.level>=u.maxlv;
  let h=`<h2>${esc(u.name)}</h2><div class="sub">${esc(u.class)} · ${esc(u.where)}</div>
  <div class="row">
   <label class="field">Level (max ${u.maxlv})<input type="number" data-f="level" min="1" max="${u.maxlv}" value="${u.level}" ${d}></label>
   <label class="field">EXP (0–99)<input type="number" data-f="exp" min="0" max="99" value="${u.exp}" ${d||(atMax?'disabled':'')}></label>
   <label class="field">HP now / max<span><input type="number" data-f="hp" min="1" max="${u.maxhp}" value="${u.hp}" ${d}> / <span class="v">${u.maxhp}</span></span></label>
  </div><table>`;
  u.stats.forEach((s,i)=>{const pct=Math.max(0,Math.min(100,100*s.value/Math.max(1,s.cap)));
   h+=`<tr><td class="n">${s.name}</td><td><input type="number" data-f="stat" data-i="${i}" value="${s.value}" min="0" max="${s.cap}" ${d}></td>
   <td class="cap">cap ${s.cap}</td><td><div class="bar"><i style="width:${pct}%"></i></div></td>
   <td class="btns"><button data-step="-1" data-i="${i}" ${d}>−</button> <button data-step="1" data-i="${i}" ${d}>+</button> <button data-max="${i}" ${d}>Max</button></td></tr>`});
  h+=`</table>`+itemsView(u,d)+(S.can_edit?'':`<div class="banner">${esc(S.link_msg)}</div>`)+`<div class="note">Values are the unit's own stats without temporary bonuses (tonics, rallies, pair-up, weapons). Caps follow the game's rules${S.patched?' plus your stat cap mod':''}. Nothing is written to your save until you save in the game.</div>`;
  return h}
function opts(selIdx,selName){let h='';const groups={};
  IT.forEach((it,i)=>{if(it[3]||i===selIdx||(S&&S.pw_items||[]).includes(i)){(groups[it[1]]=groups[it[1]]||[]).push(i)}});
  Object.keys(groups).sort((a,b)=>a-b).forEach(t=>{h+=`<optgroup label="${TY[t]}">`;groups[t].forEach(i=>h+=`<option value="${i}" ${i===selIdx?'selected':''}>${esc(i===selIdx&&selName?selName:IT[i][0])}</option>`);h+='</optgroup>'});return h}
function forgeCell(f,attr,d){if(!f)return '<span class="hint">no uses</span>';
  const st=f.mt!==undefined?` <span class="hint">Mt ${f.mt} · Hit ${f.hit} · Crit ${f.crit}</span>`:'';
  if(!f.can)return (f.level?`<b>+${f.level}</b> `:'')+'<span class="hint">'+(f.named?'named forge, left alone':f.off?'forging off':'can\'t be forged')+'</span>'+st;
  let o='';for(let l=0;l<=7;l++)o+=`<option value="${l}" ${l===f.level?'selected':''}>+${l}</option>`;
  return `<span class="hint">forge</span> <select class="ifrg" ${attr} ${d}>${o}</select>${st}`}
function itemsView(u,d){if(!IT)return '';let h='<h3>Items</h3><table>';
  for(let k=0;k<5;k++){const it=u.items[k];
    if(it){const lock=it.equipped||it.forged;
      h+=`<tr><td class="iname"><select data-k="${k}" class="isel" ${d||(lock?'disabled':'')}>${it.forged?`<option>${esc(it.name)}</option>`:opts(it.idx,it.name)}</select>${it.equipped?'<span class="tag">equipped</span>':''}${it.forged?'<span class="tag">forged</span>':''}</td>
      <td>${it.max?`<input type="number" class="iuse" data-k="${k}" min="1" max="${it.max}" value="${it.uses}" ${d||(it.forged?'disabled':'')}> / ${it.max}`:forgeCell(it.forge,`data-k="${k}"`,d)}</td>
      <td class="btns">${it.max&&!it.forged?`<button class="ifull" data-k="${k}" ${d}>Full</button>`:''} <button class="idel" data-k="${k}" ${d||(lock?'disabled':'')} title="${it.equipped?'Unequip in the game first':''}">Remove</button></td></tr>`}
    else if(k===u.items.length){h+=`<tr><td class="iname"><select class="iadd" ${d}><option value="">+ Add item…</option>${opts(-1)}</select></td><td colspan="2" class="hint">added with full uses</td></tr>`}
  }
  return h+'</table>'}
async function itemEdit(u,k,idx,uses){busy=true;const r=await post('/api/item',{addr:u.addr,person:u.person,k,idx,uses});busy=false;
  if(r.ok){const i=S.units.findIndex(x=>same_u(x,u));S.units[i]=r.unit;render();toast('Saved to game memory')}else{toast(r.error||'failed',true);load(true)}}
function convoyView(){const d=editing?'':'disabled';if(!S.convoy)return '<div class="empty">Convoy not available right now.</div>';const warn=S.can_edit?'':`<div class="banner">${esc(S.link_msg)}</div>`;
  const grp=CTABS[ctype];let h=`<h2>Convoy</h2><div class="sub">Fates stacks identical items: the number is how many copies are in that stack (up to 250).</div><div class="types">`;
  CTABS.forEach((g,i)=>{h+=`<button data-t="${i}" class="${i===ctype?'on':''}">${g.map(t=>TY[t]).join(' / ')}</button>`});h+='</div><table>';
  let rows=0;S.convoy.forEach(c=>{const it=IT[c.idx];if(!grp.includes(it[1]))return;rows++;
    h+=`<tr><td class="iname">${esc(it[0])}${c.forge&&c.forge.level?' +'+c.forge.level:''}${c.forged?'<span class="tag">forged</span>':''}${it[2]?` <span class="hint">(${c.uses}/${it[2]} uses)</span>`:''}${c.forge&&(c.forge.can||c.forge.level)?'<div>'+forgeCell(c.forge,`data-s="${c.s}" data-i="${c.idx}"`,d)+'</div>':''}</td>
    <td>× <input type="number" class="cval" data-s="${c.s}" data-i="${c.idx}" min="0" max="250" value="${c.n}" ${d||(c.forged?'disabled':'')}></td>
    <td class="btns"><button class="cadd" data-s="${c.s}" data-i="${c.idx}" data-n="${c.n}" ${d||(c.forged?'disabled':'')}>+1</button> <button class="cdel" data-s="${c.s}" data-i="${c.idx}" ${d||(c.forged?'disabled':'')}>Remove</button></td></tr>`});
  if(!rows)h+='<tr><td class="hint">Nothing of this type in the convoy.</td></tr>';
  h+=`</table><div class="addrow"><select id="cnew" ${d}><option value="">Add to convoy…</option>${IT.map((it,i)=>(it[3]||(S.pw_items||[]).includes(i))&&grp.includes(it[1])?`<option value="${i}">${esc(it[0])}</option>`:'').join('')}</select>
  <input type="number" id="cnewn" min="1" max="250" value="1" ${d}> <span class="hint">copies (full uses)</span><button id="cnewgo" class="primary" ${d}>Add</button></div>`+warn;
  return h}
async function convoySet(body){busy=true;const r=await post('/api/convoy',body);busy=false;
  if(r.ok){toast('Saved to game memory');load(true)}else{toast(r.error||'failed',true);load(true)}}
function wireConvoy(){document.querySelectorAll('.ifrg[data-s]').forEach(sl=>sl.onchange=async()=>{busy=true;const r=await post('/api/forge',{s:+sl.dataset.s,idx:+sl.dataset.i,level:+sl.value});busy=false;
    if(r.ok){toast('Saved to game memory');load(true)}else{toast(r.error||'failed',true);load(true)}});document.querySelectorAll('.types button').forEach(b=>b.onclick=()=>{ctype=+b.dataset.t;render()});
  document.querySelectorAll('.cval').forEach(inp=>{inp.addEventListener('change',()=>convoySet({s:+inp.dataset.s,idx:+inp.dataset.i,value:+inp.value}));inp.addEventListener('keydown',e=>{if(e.key==='Enter')inp.blur()})});
  document.querySelectorAll('.cadd').forEach(b=>b.onclick=()=>convoySet({s:+b.dataset.s,idx:+b.dataset.i,value:+b.dataset.n+1}));
  document.querySelectorAll('.cdel').forEach(b=>b.onclick=()=>convoySet({s:+b.dataset.s,idx:+b.dataset.i,value:0}));
  const go=$('#cnewgo');if(go)go.onclick=()=>{const i=+$('#cnew').value;if(!i)return toast('Pick an item first',true);const n=Math.max(1,Math.min(250,+$('#cnewn').value||1));convoySet({idx:i,value:n,add:true})}}
function castleView(){const d=editing?'':'disabled',C=S.castle;if(!C)return '<div class="empty">My Castle resources aren\'t available right now.</div>';
  const warn=S.can_edit?'':`<div class="banner">${esc(S.link_msg)}</div>`;
  const sec=(kind,title,lbl)=>{let h=`<h3>${title}</h3><table class="kt">`;C[kind].forEach(x=>{
    h+=`<tr><td class="iname">${esc(x.name)} <span class="hint">${esc(lbl(x))} · ${esc(x.side)}</span></td>
    <td>× <input type="number" class="kval" data-k="${kind}" data-i="${x.i}" min="0" max="99" value="${x.n}" ${d}></td>
    <td class="btns"><button class="kadd" data-k="${kind}" data-i="${x.i}" data-n="${x.n}" ${d}>+10</button> <button class="kmax" data-k="${kind}" data-i="${x.i}" ${d}>Max</button></td></tr>`});return h+'</table>'};
  return `<h2>My Castle</h2><div class="sub">Foods for the mess hall and ores for forging. The game keeps at most 99 of each.</div>`+
    sec('food','Foods',x=>x.what+' nutrients')+sec('ore','Ores',x=>'forges '+x.what)+warn+
    '<div class="note">Changes go into the running game right away. Nothing is written to your save until you save in the game.</div>'}
async function castleSet(kind,i,value){busy=true;const r=await post('/api/castle',{kind,i,value});busy=false;
  if(r.ok){toast('Saved to game memory');load(true)}else{toast(r.error||'failed',true);load(true)}}
function wireCastle(){document.querySelectorAll('.kval').forEach(inp=>{inp.addEventListener('change',()=>castleSet(inp.dataset.k,+inp.dataset.i,+inp.value));inp.addEventListener('keydown',e=>{if(e.key==='Enter')inp.blur()})});
  document.querySelectorAll('.kadd').forEach(b=>b.onclick=()=>castleSet(b.dataset.k,+b.dataset.i,Math.min(99,+b.dataset.n+10)));
  document.querySelectorAll('.kmax').forEach(b=>b.onclick=()=>castleSet(b.dataset.k,+b.dataset.i,99))}
let M=null,MC=null,MEN=true,MODEDIT=false;
const SN=['HP','Str','Mag','Skl','Spd','Lck','Def','Res'];
const PWO=['corrin','takumi','ryoma','leo','xander','ophelia'],PWN={corrin:'Corrin',takumi:'Takumi',ryoma:'Ryoma',leo:'Leo',xander:'Xander',ophelia:'Ophelia'};
const PWW={corrin:'Yato (all forms), Ganglari',takumi:'Fujin Yumi',ryoma:'Raijinto',leo:'Brynhildr',xander:'Siegfried',ophelia:'Missiletainn'};
async function loadMod(){try{M=await (await fetch('/api/mod')).json()}catch(e){M=null}
  if(M&&!MC){const f=M.files||{};MC=Object.assign({},M.default,f.saved||M.running||{});MEN=!(f.state&&f.state.startsWith('off'))}
  if(view==='mod'&&!MODEDIT)render()}
function describe(c){if(!c)return '';const p=[];
  if(c.lvl_on)p.push(new Set(c.lvl_bonuses).size===1?'+'+c.lvl_bonuses[0]+' per stat on level-up':'level-up '+c.lvl_bonuses.map((v,i)=>SN[i]+' +'+v).join(', '));if(c.exp_on)p.push('EXP ×'+c.exp_mult);if(c.wexp_on)p.push('weapon EXP ×'+c.wexp_mult);
  if(c.sup_on)p.push('supports ×'+c.sup_mult);if(c.cap_on&&c.cap_stats.length)p.push('caps '+c.cap_stats.map(i=>SN[i]+' '+c.cap_values[i-1]).join(', '));
  if(c.pw_on&&c.pw_owners.length)p.push(c.pw_owners.length===6?'personal weapons for everyone':'personal weapons of '+c.pw_owners.map(o=>PWN[o]).join(', ')+' for everyone');
  if(c.link_on)p.push('editor link');
  return p.join(' · ')||'everything off'}
function same(a,b){return a&&b&&JSON.stringify(Object.keys(M.default).map(k=>a[k]))===JSON.stringify(Object.keys(M.default).map(k=>b[k]))}
function modView(){if(!M||!MC)return '<div class="empty">Loading…</div>';const f=M.files||{},c=MC,R=M.ranges;
  const num=(k)=>`<input type="number" data-k="${k}" min="${R[k][0]}" max="${R[k][1]}" value="${c[k]}">`;
  const sw=(k,label)=>`<label class="sw"><input type="checkbox" data-on="${k}" ${c[k]?'checked':''}> ${label}</label>`;
  let run;if(M.running_state==='mod')run='Running game: '+describe(M.running);else if(M.running_state==='none')run='Running game: no mod loaded';else if(M.running_state==='offline')run='Running game: not connected';else run='Running game: a different or older patch';
  let saved=f.state==='none'?'No patch file yet.':f.state==='off'?'Mod is switched off (file set aside).':f.state&&f.state.endsWith('custom')?'The patch file there isn\'t one this editor made; saving replaces it (the old one is kept as code.ips.bak).':'Saved file: '+describe(f.saved);
  const pending=(f.state==='on'&&!(M.running_state==='mod'&&same(f.saved,M.running)))||(f.state==='off'&&M.running_state==='mod');
  return `<h2>Mod settings</h2><div class="sub">Writes code.ips into Azahar's mods folder. Changes apply the next time the game starts.</div>
  <label class="master"><input type="checkbox" id="men" ${MEN?'checked':''}> Mod enabled</label>
  <div class="banner">${saved}<br>${run}${pending?'<br><b>Restart the game to apply the saved settings.</b>':''}</div>
  <div class="mod" id="modgrid" style="${MEN?'':'opacity:.45'}">
   ${sw('lvl_on','Level-up')}<div class="opt ${c.lvl_on?'':'off'}">${SN.map((n,i)=>`<label class="chk">${n} + <input type="number" data-lb="${i}" min="${M.lvl_range[0]}" max="${M.lvl_range[1]}" value="${c.lvl_bonuses[i]}" style="width:64px"></label>`).join(' ')} <span>(added to your units' stats each level, never past caps; 0 = that stat doesn't grow. Off = normal growth rolls.)</span></div>
   ${sw('exp_on','Unit EXP')}<div class="opt ${c.exp_on?'':'off'}">× ${num('exp_mult')} <span>(still one level per action at most)</span></div>
   ${sw('wexp_on','Weapon rank EXP')}<div class="opt ${c.wexp_on?'':'off'}">× ${num('wexp_mult')} <span>(only EXP earned in battle/castle; stops at the class's rank limit)</span></div>
   ${sw('sup_on','Support points')}<div class="opt ${c.sup_on?'':'off'}">× ${num('sup_mult')} <span>(the game's own +1 runs that many times, so ranks still unlock one conversation at a time)</span></div>
   ${sw('link_on','Live editor link')}<div class="opt ${c.link_on?'':'off'}">lets this editor change the game (Azahar's RPC can't write where Fates keeps units, so the game copies the changes in once per frame). Off = the editor can only look.</div>
   ${sw('pw_on','Personal weapons')}<div class="opt ${c.pw_on?'':'off'}">${PWO.map(o=>`<label class="chk" title="${PWW[o]}"><input type="checkbox" data-pw="${o}" ${c.pw_owners.includes(o)?'checked':''}>${PWN[o]}'s</label>`).join(' ')} <span>(anyone whose class uses that weapon kind can use the ticked owners' weapons: ${PWO.map(o=>PWW[o]).join(', ')}. Rank and weapon kind rules stay.)</span></div>
   ${sw('cap_on','Stat caps')}<div class="opt ${c.cap_on?'':'off'}">${[1,2,3,4,5,6,7].map(i=>`<label class="chk"><input type="checkbox" data-stat="${i}" ${c.cap_stats.includes(i)?'checked':''}>${SN[i]} <input type="number" data-cap="${i}" min="${M.cap_range[0]}" max="${M.cap_range[1]}" value="${c.cap_values[i-1]}" style="width:64px"></label>`).join(' ')} <span>(your units; ticked stats use the cap you set, unticked ones the game's normal cap; HP always keeps its normal cap; 1–223)</span></div>
  </div>
  <div class="addrow"><button id="msave" class="primary">Save</button><button id="mreset">Defaults</button><span class="hint" id="mdirty"></span></div>
  <div class="note">Turning the stat cap off (or lowering it) doesn't erase anything: stats above the cap just show capped until it's raised again.
  Azahar folder: <code>${esc(f.folder||'')}</code>${f.folder_ok?'':' <b>(not found)</b>'} <button id="mfold">Change…</button></div>`}
function wireMod(){const g=$('#card');if(!M||!MC)return;
  const dirty=()=>{MODEDIT=true;$('#mdirty').textContent='Unsaved changes'};
  g.querySelectorAll('[data-on]').forEach(x=>x.onchange=()=>{MC[x.dataset.on]=x.checked;x.closest('.sw').nextElementSibling.classList.toggle('off',!x.checked);dirty()});
  g.querySelectorAll('input[data-k]').forEach(x=>x.onchange=()=>{const R=M.ranges[x.dataset.k];let v=Math.round(+x.value);v=Math.max(R[0],Math.min(R[1],isNaN(v)?R[0]:v));x.value=v;MC[x.dataset.k]=v;dirty()});
  g.querySelectorAll('[data-lb]').forEach(x=>x.onchange=()=>{const R=M.lvl_range;let v=Math.round(+x.value);v=Math.max(R[0],Math.min(R[1],isNaN(v)?10:v));x.value=v;MC.lvl_bonuses=MC.lvl_bonuses.slice();MC.lvl_bonuses[+x.dataset.lb]=v;dirty()});
  g.querySelectorAll('[data-cap]').forEach(x=>x.onchange=()=>{const R=M.cap_range;let v=Math.round(+x.value);v=Math.max(R[0],Math.min(R[1],isNaN(v)?200:v));x.value=v;MC.cap_values=MC.cap_values.slice();MC.cap_values[+x.dataset.cap-1]=v;dirty()});
  g.querySelectorAll('[data-pw]').forEach(x=>x.onchange=()=>{const o=x.dataset.pw;MC.pw_owners=x.checked?PWO.filter(k=>k===o||MC.pw_owners.includes(k)):MC.pw_owners.filter(k=>k!==o);dirty()});
  g.querySelectorAll('[data-stat]').forEach(x=>x.onchange=()=>{const i=+x.dataset.stat;MC.cap_stats=x.checked?[...new Set([...MC.cap_stats,i])].sort():MC.cap_stats.filter(s=>s!==i);dirty()});
  const men=$('#men');if(men)men.onchange=()=>{MEN=men.checked;$('#modgrid').style.opacity=MEN?'':'.45';dirty()};
  const sv=$('#msave');if(sv)sv.onclick=async()=>{const r=await post('/api/mod',{cfg:MC,enabled:MEN});if(r.ok){MODEDIT=false;toast(MEN?'Saved. Restart the game to apply.':'Mod switched off. Restart the game to apply.');M.files=r.files;render()}else toast(r.error||'failed',true)};
  const rs=$('#mreset');if(rs)rs.onclick=()=>{MC=Object.assign({},M.default);MEN=true;MODEDIT=false;render();dirty()};
  const fd=$('#mfold');if(fd)fd.onclick=async()=>{const v=prompt('Azahar user folder (the one containing load, sdmc, nand):',(M.files||{}).folder||'');if(v){const r=await post('/api/mod',{folder:v});if(r.ok){M.files=r.files;render()}else toast(r.error,true)}}}
async function edit(u,field,value,stat){busy=true;
  const r=await post('/api/edit',{addr:u.addr,person:u.person,field,value,stat});busy=false;
  if(r.ok){const i=S.units.findIndex(x=>same_u(x,u));S.units[i]=r.unit;render();toast('Saved to game memory')}else{toast(r.error||'failed',true);load(true)}}
function wire(u){document.querySelectorAll('#card input[type=number]').forEach(inp=>{
   if(!inp.dataset.f)return;
   inp.addEventListener('change',()=>edit(u,inp.dataset.f,+inp.value,inp.dataset.i));
   inp.addEventListener('keydown',e=>{if(e.key==='Enter')inp.blur()})});
  document.querySelectorAll('#card button[data-step]').forEach(b=>b.onclick=()=>{const i=+b.dataset.i;edit(u,'stat',u.stats[i].value+ +b.dataset.step,i)});
  document.querySelectorAll('#card button[data-max]').forEach(b=>b.onclick=()=>{const i=+b.dataset.max;edit(u,'stat',u.stats[i].cap,i)});
  document.querySelectorAll('.isel').forEach(sl=>sl.onchange=()=>{const i=+sl.value;itemEdit(u,+sl.dataset.k,i,IT[i][2])});
  document.querySelectorAll('.iuse').forEach(inp=>{inp.addEventListener('change',()=>{const it=u.items[+inp.dataset.k];itemEdit(u,+inp.dataset.k,it.idx,+inp.value)});inp.addEventListener('keydown',e=>{if(e.key==='Enter')inp.blur()})});
  document.querySelectorAll('.ifrg[data-k]').forEach(sl=>sl.onchange=async()=>{busy=true;const r=await post('/api/forge',{addr:u.addr,person:u.person,k:+sl.dataset.k,level:+sl.value});busy=false;
    if(r.ok){const i=S.units.findIndex(x=>same_u(x,u));S.units[i]=r.unit;render();toast('Saved to game memory')}else{toast(r.error||'failed',true);load(true)}});
  document.querySelectorAll('.ifull').forEach(b=>b.onclick=()=>{const it=u.items[+b.dataset.k];itemEdit(u,+b.dataset.k,it.idx,it.max)});
  document.querySelectorAll('.idel').forEach(b=>b.onclick=()=>itemEdit(u,+b.dataset.k,0,0));
  const add=document.querySelector('.iadd');if(add)add.onchange=()=>{const i=+add.value;if(i)itemEdit(u,u.items.length,i,IT[i][2])}}
$('#lock').onchange=e=>{editing=e.target.checked;render()};
$('#filter').oninput=render;$('#tabU').onclick=()=>{view='units';render()};$('#tabC').onclick=()=>{view='convoy';render()};$('#tabK').onclick=()=>{view='castle';render()};$('#tabM').onclick=()=>{view='mod';MODEDIT=false;loadMod()};$('#refresh').onclick=()=>load(true);
$('#goldset').onclick=async()=>{const r=await post('/api/gold',{value:+$('#gold').value});if(r.ok){S.gold=r.gold;$('#gold').value=r.gold;toast('Gold set to '+r.gold)}else toast(r.error,true)};
let lastHK=null;
async function hk(){try{const j=await (await fetch('/api/hotkey')).json();$('#hk').checked=j.enabled;$('#hkwrap').title=j.status+' · put the cursor on a unit that already acted and click the right stick (or press F1)';
  $('#hklearn').textContent=j.learning?'Press a button…':'Learn button';$('#hkst').textContent=j.status;
  if(j.last&&j.last.time&&JSON.stringify(j.last)!==lastHK){if(lastHK!==null)toast(j.last.ok?'Refreshed '+j.last.refreshed.join(' & '):'Refresh: '+j.last.error,!j.last.ok);lastHK=JSON.stringify(j.last)}else if(lastHK===null)lastHK=JSON.stringify(j.last)}catch(e){}}
$('#hklearn').onclick=async()=>{await post('/api/hotkey',{learn:true});toast('Press the right stick (or the button you want) on your controller');hk()};
$('#hk').onchange=async e=>{await post('/api/hotkey',{enabled:e.target.checked});toast(e.target.checked?'Right-stick refresh on':'Right-stick refresh off')};
load(true);hk();loadMod();setInterval(()=>{if(!document.hidden){load(false);hk()}},1000);setInterval(()=>{if(!document.hidden&&view==='mod')loadMod()},4000);
</script></body></html>
"""

def make_handler(game, hotkey=None, mods=None):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, body, ctype='application/json'):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code); self.send_header('Content-Type', ctype)
            self.send_header('Cache-Control', 'no-store'); self.send_header('Content-Length', str(len(data)))
            self.end_headers(); self.wfile.write(data)
        def _guard(self):
            host = (self.headers.get('Host') or '').split(':')[0]
            return host in ('127.0.0.1', 'localhost')
        def do_GET(self):
            if not self._guard(): return self._send(403, {'error': 'forbidden'})
            if self.path in ('/', '/index.html'):
                return self._send(200, PAGE.encode('utf-8'), 'text/html; charset=utf-8')
            if self.path == '/api/mod':
                try:
                    game.attach(); run = game.running_mod()
                except (RPCError, OSError):
                    run = 'offline'
                return self._send(200, {'running': run if isinstance(run, dict) else None,
                                        'running_state': 'mod' if isinstance(run, dict) else (run or 'unknown'),
                                        'files': mods.status() if mods else None,
                                        'default': PATCH['default'], 'ranges': PATCH['ranges'],
                                        'cap_range': PATCH['cap_range'], 'lvl_range': PATCH['lvl_range']})
            if self.path == '/api/hotkey':
                h = hotkey
                return self._send(200, {'enabled': bool(h and h.enabled), 'status': h.status if h else 'off', 'last': h.last if h else None,
                                        'learning': bool(h and h.learning), 'joy_button': h.joy_button if h else None})
            if self.path == '/api/items':
                return self._send(200, {'items': ITEMS, 'types': ITEM_TYPES})
            if self.path == '/api/state':
                try: return self._send(200, game.state())
                except (RPCError, OSError) as e: return self._send(200, {'connected': False, 'error': str(e)})
            self._send(404, {'error': 'not found'})
        def do_POST(self):
            if not self._guard() or self.headers.get('X-FE14') != '1':
                return self._send(403, {'error': 'forbidden'})
            try:
                req = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
                if self.path == '/api/edit':
                    return self._send(200, {'ok': True, 'unit': game.edit(req['addr'], req['person'], req['field'], req['value'], req.get('stat'))})
                if self.path == '/api/hotkey':
                    if hotkey:
                        if 'enabled' in req:
                            hotkey.enabled = bool(req['enabled']); hotkey.save()
                        if req.get('learn'):
                            hotkey.learning = True
                        if req.get('forget'):
                            hotkey.joy_button = None; hotkey.learning = False; hotkey.save()
                    return self._send(200, {'ok': True, 'enabled': bool(hotkey and hotkey.enabled)})
                if self.path == '/api/mod':
                    if not mods:
                        raise ValueError('mod settings unavailable')
                    if 'folder' in req:
                        mods.settings['azahar_dir'] = str(req['folder']).strip(); mods.settings.save()
                        return self._send(200, {'ok': True, 'files': mods.status()})
                    st = mods.save(mod_norm(req.get('cfg')), bool(req.get('enabled', True)))
                    return self._send(200, {'ok': True, 'files': st})
                if self.path == '/api/refresh':
                    return self._send(200, game.refresh_at_cursor())
                if self.path == '/api/item':
                    return self._send(200, {'ok': True, 'unit': game.set_item(req['addr'], req['person'], req['k'], req['idx'], req.get('uses', 0))})
                if self.path == '/api/convoy':
                    return self._send(200, {'ok': True, 'value': game.set_convoy(req.get('s', -1), req['idx'], req['value'], bool(req.get('add')))})
                if self.path == '/api/forge':
                    if 's' in req:
                        return self._send(200, {'ok': True, 'value': game.set_convoy_forge(req['s'], req['idx'], req['level'])})
                    return self._send(200, {'ok': True, 'unit': game.set_forge(req['addr'], req['person'], req['k'], req['level'])})
                if self.path == '/api/castle':
                    return self._send(200, {'ok': True, 'value': game.set_castle(req['kind'], req['i'], req['value'])})
                if self.path == '/api/gold':
                    return self._send(200, {'ok': True, 'gold': game.set_gold(req['value'])})
                self._send(404, {'error': 'not found'})
            except (ValueError, KeyError, RPCError, OSError) as e:
                self._send(200, {'ok': False, 'error': str(e)})
    return H

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--port', type=int, default=8814)
    ap.add_argument('--rpc-port', type=int, default=45987)
    ap.add_argument('--no-browser', action='store_true')
    a = ap.parse_args()
    game = Game(AzaharRPC(port=a.rpc_port))
    settings = Settings(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fe14_editor_settings.json'))
    hotkey = Hotkey(game, settings)
    threading.Thread(target=hotkey.run, daemon=True).start()
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), make_handler(game, hotkey, ModFiles(settings)))
    url = f'http://127.0.0.1:{a.port}/'
    print(f'FE14 Live Editor running at {url}  (Ctrl+C to stop)')
    print('Right-stick click (or F1) on a unit that has already acted gives it another turn.')
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try: srv.serve_forever()
    except KeyboardInterrupt: pass

if __name__ == '__main__':
    main()
