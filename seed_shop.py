import os
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

DB_PATH = os.getenv("DB_PATH", "data/dayz.sqlite3")
TYPES_XML_PATH = "types.xml"

# Категории магазина (совпадают с DEFAULT_SHOP_CATEGORIES + Транспорт)
CATEGORIES: list[tuple[str, str, int]] = [
    ("weapon", "🔫 Оружие", 10),
    ("ammo", "🧨 Патроны и БК", 20),
    ("medical", "💊 Медицина", 30),
    ("food", "🥫 Еда и вода", 40),
    ("resources", "🪵 Стройка и рем.", 50),
    ("gear", "🎒 Снаряжение", 60),
    ("vehicles", "🚗 Транспорт", 70),
]

# Читаемые русские названия для популярных предметов
RU_NAMES: dict[str, str] = {
    # Штурмовое оружие
    "M4A1": "Штурмовая винтовка M4-A1",
    "M4A1_Black": "Штурмовая винтовка M4-A1 (Чёрная)",
    "M4A1_Green": "Штурмовая винтовка M4-A1 (Зелёная)",
    "M16A2": "Штурмовая винтовка M16-A2",
    "Aug": "Штурмовая винтовка Steyr AUG A3",
    "AugShort": "Карабин Steyr AUG A1",
    "FAMAS": "Штурмовая винтовка FAMAS F1",
    "AKM": "Автомат АКМ",
    "AKM_Gold": "Автомат АКМ (Золотой)",
    "AK74": "Автомат АК-74",
    "AK74_Black": "Автомат АК-74 (Чёрный)",
    "AK74_Green": "Автомат АК-74 (Зелёный)",
    "AKS74U": "Автомат АКС-74У",
    "AKS74U_Black": "Автомат АКС-74У (Чёрный)",
    "AKS74U_Green": "Автомат АКС-74У (Зелёный)",
    "AK101": "Автомат АК-101",
    "AK101_Black": "Автомат АК-101 (Чёрный)",
    "AK101_Green": "Автомат АК-101 (Зелёный)",
    "ASVAL": "Автомат АС «Вал»",
    "VSS": "Винтовка ВСС «Винторез»",
    "Vikhr": "Автомат СР-3М «Вихрь»",
    "FAL": "Боевая винтовка FN FAL (LAR)",
    "M14": "Винтовка M14 (DMR)",
    "SCARH": "Штурмовая винтовка FN SCAR-H",
    "SCARH_Black": "Штурмовая винтовка FN SCAR-H (Чёрная)",
    "SCARL": "Штурмовая винтовка FN SCAR-L",
    "SCARL_Black": "Штурмовая винтовка FN SCAR-L (Чёрная)",
    "SKS": "Карабин СКС",
    # Снайперское и охотничье
    "SVD": "Снайперская винтовка СВД",
    "SVD_Wooden": "Снайперская винтовка СВД (Дерево)",
    "SV98": "Снайперская винтовка СВ-98",
    "Winchester70": "Винтовка Winchester Model 70",
    "Mosin9130": "Винтовка Мосина",
    "CZ550": "Карабин CZ 550",
    "CZ527": "Карабин CZ 527",
    "Scout": "Винтовка Steyr Scout",
    "Scout_Chernarus": "Винтовка Steyr Scout (Чернарусь)",
    "B95": "Двуствольный штуцер Blaze B95",
    "Repeater": "Карабин Repeater",
    "Izh18": "Одностволка ИЖ-18",
    # ПП и дробовики
    "MP5K": "Пистолет-пулемёт HK MP5-K",
    "UMP45": "Пистолет-пулемёт HK UMP45",
    "PP19": "Пистолет-пулемёт ПП-19 «Бизон»",
    "CZ61": "Пистолет-пулемёт CZ 61 «Скорпион»",
    "PM73Rak": "Пистолет-пулемёт PM-73 RAK",
    "Saiga": "Дробовик Сайга-12К",
    "Mp133Shotgun": "Дробовик МР-133",
    "R12": "Дробовик Benelli M4 (R12)",
    "Izh43Shotgun": "Двустволка ИЖ-43",
    "Izh18Shotgun": "Обрез ИЖ-18 (дробовик)",
    # Пистолеты и гранатомёты
    "Deagle": "Пистолет Desert Eagle",
    "Deagle_Gold": "Пистолет Desert Eagle (Золотой)",
    "FNX45": "Пистолет FNX-45",
    "Glock19": "Пистолет Glock 19",
    "Colt1911": "Пистолет Colt 1911",
    "Engraved1911": "Пистолет Colt 1911 (Гравировка)",
    "CZ75": "Пистолет CZ 75",
    "Magnum": "Револьвер Magnum .357",
    "Magnum_Gold": "Револьвер Magnum (Золотой)",
    "MakarovIJ70": "Пистолет ПМ (ИЖ-70)",
    "MKII": "Пистолет Ruger MK II (.22)",
    "P1": "Пистолет Walther P1",
    "Longhorn": "Охотничий пистолет Longhorn (.308)",
    "M79": "Гранатомёт M79 (40 мм)",
    # Взрывчатка и спецсредства
    "Plastic_Explosive": "Пластид (C4)",
    "RemoteDetonator": "Дистанционный взрыватель",
    "ClaymoreMine": "Противопехотная мина Claymore",
    "LandMineTrap": "Противопехотная мина ПМН",
    "M67Grenade": "Осколочная граната M67",
    "RGD5Grenade": "Осколочная граната РГД-5",
    "FlashGrenade": "Светошумовая граната M84",
    "Ammo_40mm_Explosive": "Выстрел 40 мм осколочный",
    "Ammo_40mm_Chemgas": "Выстрел 40 мм с хим. газом",
    # Топ-снаряжение и стройка
    "NVGoggles": "Прибор ночного видения (ПНВ)",
    "NVGHeadstrap": "Ремешок для ПНВ на голову",
    "PlateCarrierVest": "Бронежилет с плитами (Песок)",
    "PlateCarrierVest_Black": "Бронежилет с плитами (Чёрный)",
    "PlateCarrierVest_Camo": "Бронежилет с плитами (Камуфляж)",
    "PlateCarrierVest_Green": "Бронежилет с плитами (Зелёный)",
    "Mich2001Helmet": "Тактический шлем MICH 2001",
    "GorkaHelmet": "Шлем «Алтын» (Горка)",
    "GorkaHelmetVisor": "Забрало для шлема «Алтын»",
    "AliceBag_Black": "Полевой рюкзак ALICE (Чёрный)",
    "AliceBag_Camo": "Полевой рюкзак ALICE (Камуфляж)",
    "AliceBag_Green": "Полевой рюкзак ALICE (Зелёный)",
    "Barrel_Green": "Бочка (Зелёная)",
    "Barrel_Blue": "Бочка (Синяя)",
    "Barrel_Red": "Бочка (Красная)",
    "Barrel_Yellow": "Бочка (Жёлтая)",
    "NailBox": "Коробка гвоздей (70 шт.)",
    "CombinationLock4": "Кодовый замок (4 цифры)",
    "CombinationLock": "Кодовый замок (3 цифры)",
    "DigitalCodeLock": "Электронный кодовый замок",
    "SeaChest": "Морской сундук",
    "LargeTent": "Большая армейская палатка",
    "CarTent": "Автомобильная палатка",
    "MediumTent": "Средняя туристическая палатка",
    "MediumTent_Green": "Средняя палатка (Зелёная)",
    "PunchedCard": "Перфокарта доступа в бункер",
    "AntiChemInjector": "Антидот PO-X (инжектор)",
}

# Исключения (технические, неспавнящиеся или мусорные классы)
EXCLUDE_PREFIXES = (
    "Zmb", "Animal_", "Land_", "StaticObj_", "Wreck_", "Plant_",
    "Fireplace", "GardenPlot", "UndergroundStash", "Dead",
    "EasterEgg", "Bonfire", "ChristmasTree", "ContaminatedArea",
    "MorsecodeLeaflet", "ScientificBriefcase", "GunCase",
)
EXCLUDE_SUFFIXES = ("_Opened", "_Ruined", "_Applied", "_Open")
EXCLUDE_EXACT = {
    "Fence", "Watchtower", "ShelterSite", "ShelterFabric", "ShelterLeather",
    "ShelterStick", "HumanSteakMeat", "Guts", "SmallGuts", "Bone",
    "ChickenFeather", "Stone", "SmallStone", "Firewood", "WoodenLog",
    "WoodenPlank", "WoodenStick", "LongWoodenStick", "Bark_Birch",
    "Bark_Oak", "PlantMaterial", "Paper", "Worm", "Bait", "BoneBait",
    "Nail", "HeadlightH7", "RemoteDetonatorReceiver", "RemoteDetonatorTrigger",
    "CivilianSedan", "CivilianSedan_Black", "CivilianSedan_Wine",
    "OffroadHatchback", "OffroadHatchback_Blue", "OffroadHatchback_White",
    "Offroad_02", "Offroad_02_Beige", "Sedan_02", "Sedan_02_Grey", "Sedan_02_Red",
    "Truck_01_Covered", "Truck_01_Covered_Blue", "Truck_01_Covered_Orange",
    "Boat_01_Black", "Boat_01_Blue", "Boat_01_Camo", "Boat_01_Orange",
    "Motorbike_01_Blue", "Motorbike_01_Red", "Motorbike_01_Yellow",
    "Motorbike_02_Blue", "Motorbike_02_Green", "Motorbike_02_Red", "Motorbike_02_Yellow",
}
def _round_price(raw: float) -> int:
    if raw <= 50:
        return max(15, int(round(raw / 5.0) * 5))
    if raw <= 300:
        return int(round(raw / 10.0) * 10)
    if raw <= 1500:
        return int(round(raw / 25.0) * 25)
    return int(round(raw / 50.0) * 50)


def classify_and_price(el: ET.Element) -> tuple[str, str, str, int] | None:
    name = el.attrib.get("name", "").strip()
    if not name or name in EXCLUDE_EXACT:
        return None
    if name.startswith(EXCLUDE_PREFIXES) or name.endswith(EXCLUDE_SUFFIXES):
        return None

    nominal = int(el.findtext("nominal", "0"))
    cat_tag = el.find("category")
    xml_cat = cat_tag.attrib.get("name", "") if cat_tag is not None else ""
    flags = el.find("flags")
    crafted = flags.attrib.get("crafted", "0") if flags is not None else "0"
    deloot = flags.attrib.get("deloot", "0") if flags is not None else "0"

    usages = {u.attrib.get("name", "") for u in el.findall("usage")}
    values = {v.attrib.get("name", "") for v in el.findall("value")}

    # Пропускаем сезонный хлам и самоделки с nominal=0 (кроме редких скинов оружия/обвесов/брони)
    if "SeasonalEvent" in usages:
        return None
    if nominal == 0 and crafted == "1" and not any(
        k in name for k in ("AK", "M4", "Ghillie", "ImprovisedExplosive", "ImprovisedSuppressor")
    ):
        return None
    # Пропускаем десятки однотипных гражданских кепок/повязок/штанов с nominal=0
    if nominal == 0 and xml_cat == "clothes" and not any(
        k in name for k in ("PlateCarrier", "BallisticHelmet", "Ghillie", "NBC", "ColdOperation", "WinterMilitary")
    ):
        return None

    # Базовый множитель редкости (калибровка: 1 час онлайна = 60 монет, килл = 40..200 монет)
    rarity_mult = 1.0
    if "ContaminatedArea" in usages:
        rarity_mult *= 2.4
    if "Unique" in values:
        rarity_mult *= 2.2
    if deloot == "1":
        rarity_mult *= 1.6
    if "Tier4" in values and "Tier3" not in values:
        rarity_mult *= 1.5
    elif "Tier3" in values:
        rarity_mult *= 1.25

    if nominal == 0:
        rarity_mult *= 1.35
    elif nominal <= 2:
        rarity_mult *= 1.5
    elif nominal <= 5:
        rarity_mult *= 1.25
    elif nominal >= 50:
        rarity_mult *= 0.8

    # 1. ТРАНСПОРТ И ЗАПЧАСТИ
    vehicle_misc = {
        "CarBattery", "TruckBattery", "CarRadiator", "SparkPlug",
        "GlowPlug", "TireRepairKit", "HeadlightH7_Box", "CanisterGasoline",
    }
    if xml_cat == "lootdispatch" or name in vehicle_misc:
        if "Door" in name or "Hood" in name or "Trunk" in name:
            if "Rust" in name:
                return None  # Не засоряем магазин ржавыми деталями, оставляем целые
            return ("vehicles", "Кузовные детали", name, _round_price(180 * rarity_mult))
        if "Wheel" in name:
            return ("vehicles", "Колёса и ремонт", name, _round_price(220 * rarity_mult))
        return ("vehicles", "Аккумуляторы и расходники", name, _round_price(160 * rarity_mult))

    # 2. МЕДИЦИНА
    med_items = {
        "BandageDressing": ("Перевязка и кровь", 35),
        "SalineBag": ("Перевязка и кровь", 75),
        "SalineBagIV": ("Перевязка и кровь", 110),
        "BloodBagEmpty": ("Перевязка и кровь", 45),
        "BloodTestKit": ("Перевязка и кровь", 30),
        "StartKitIV": ("Перевязка и кровь", 40),
        "TetracyclineAntibiotics": ("Препараты и стимуляторы", 85),
        "CharcoalTablets": ("Препараты и стимуляторы", 60),
        "PainkillerTablets": ("Препараты и стимуляторы", 50),
        "VitaminBottle": ("Препараты и стимуляторы", 65),
        "ChelatingTablets": ("Препараты и стимуляторы", 120),
        "Epinephrine": ("Препараты и стимуляторы", 130),
        "Morphine": ("Препараты и стимуляторы", 140),
        "AntiChemInjector": ("Препараты и стимуляторы", 650),
        "DisinfectantAlcohol": ("Дезинфекция и аптечки", 40),
        "DisinfectantSpray": ("Дезинфекция и аптечки", 45),
        "IodineTincture": ("Дезинфекция и аптечки", 45),
        "Thermometer": ("Дезинфекция и аптечки", 30),
        "FirstAidKit": ("Дезинфекция и аптечки", 90),
    }
    if name in med_items:
        sub, base = med_items[name]
        return ("medical", sub, name, _round_price(base))

    # 3. ПАТРОНЫ, МАГАЗИНЫ, ВЗРЫВЧАТКА
    if name.startswith("AmmoBox_"):
        base = 110 if any(c in name for c in ("308", "762x54", "9x39AP")) else 80
        return ("ammo", "Патроны в коробках", name, _round_price(base * rarity_mult))
    if name.startswith("Ammo_"):
        if "40mm_Explosive" in name:
            return ("ammo", "Взрывчатка и гранаты", name, 650)
        if "40mm_Chemgas" in name:
            return ("ammo", "Взрывчатка и гранаты", name, 550)
        if "40mm_Smoke" in name:
            return ("ammo", "Взрывчатка и гранаты", name, 140)
        base = 65 if any(c in name for c in ("308", "762x54", "9x39")) else 45
        return ("ammo", "Патроны россыпью", name, _round_price(base * rarity_mult))
    if name.startswith("Mag_"):
        base = (
            140
            if any(c in name for c in ("Drum", "60Rnd", "45Rnd", "64Rnd", "FAL", "SVD", "SV98", "VAL", "VSS"))
            else 75
        )
        return ("ammo", "Магазины", name, _round_price(base * rarity_mult))
    if xml_cat == "explosives" or name in ("RemoteDetonator", "ImprovisedExplosive"):
        if name in ("Plastic_Explosive", "ImprovisedExplosive"):
            return ("ammo", "Взрывчатка и гранаты", name, 1800)
        if name == "RemoteDetonator":
            return ("ammo", "Взрывчатка и гранаты", name, 900)
        if name in ("ClaymoreMine", "LandMineTrap"):
            return ("ammo", "Взрывчатка и гранаты", name, 850)
        if "Grenade" in name and "Smoke" not in name and "Flash" not in name:
            return ("ammo", "Взрывчатка и гранаты", name, 320)
        return ("ammo", "Взрывчатка и гранаты", name, 160)
    # 4. ОРУЖИЕ И ОБВЕСЫ
    if xml_cat == "weapons":
        if "Optic" in name or "Scope" in name:
            base = (
                450
                if any(k in name for k in ("Kazuar", "Starlight"))
                else (240 if any(k in name for k in ("ACOG", "Hunting", "PSO", "MK4")) else 130)
            )
            return ("weapon", "Оптика и прицелы", name, _round_price(base * rarity_mult))
        if any(k in name for k in ("Suppressor", "Compensator", "Bayonet", "Light", "Bttstck", "Hndgrd")):
            base = 350 if ("Suppressor" in name and "Pistol" not in name and "Improvised" not in name) else 110
            return ("weapon", "Глушители и обвесы", name, _round_price(base * rarity_mult))
        if name == "PunchedCard":
            return ("gear", "Спецсредства и оптика", name, 1500)
        if name == "M79":
            return ("weapon", "Тяжёлое и спец. оружие", name, 2400)
        if any(name.startswith(p) for p in ("M4A1", "M16", "Aug", "FAMAS", "AK", "ASVAL", "VSS", "Vikhr", "FAL", "SCAR", "SKS")):
            base = 950 if any(p in name for p in ("M4A1", "FAL", "Aug", "ASVAL", "SCARH")) else 680
            return ("weapon", "Штурмовые винтовки", name, _round_price(base * rarity_mult))
        if any(name.startswith(p) for p in ("SVD", "SV98", "M14", "Winchester", "Mosin", "CZ550", "CZ527", "Scout", "B95", "SSG82", "Repeater", "Izh18", "LeeEnfield", "Crossbow")):
            base = 1100 if any(p in name for p in ("SVD", "SV98", "M14")) else 420
            return ("weapon", "Снайперские и охотничьи", name, _round_price(base * rarity_mult))
        if any(name.startswith(p) for p in ("MP5", "UMP", "PP19", "CZ61", "PM73", "Saiga", "Mp133", "R12", "Izh43")):
            return ("weapon", "ПП и дробовики", name, _round_price(340 * rarity_mult))
        return ("weapon", "Пистолеты", name, _round_price(180 * rarity_mult))

    # 5. ЕДА И ВОДА
    if xml_cat == "food" or name == "WaterBottle":
        if name.endswith(("Seeds", "SeedsPack")):
            return ("food", "Семена и фермерство", name, 45)
        if name in ("WaterBottle", "Canteen") or "SodaCan" in name:
            base = 95 if name == "Canteen" else (55 if name == "WaterBottle" else 30)
            return ("food", "Вода и напитки", name, base)
        if "Can" in name or name in ("TacticalBaconCan", "Honey", "Marmalade", "Rice", "PowderedMilk", "BoxCerealCrunchin", "BrisketSpread", "Pajka", "Pate", "Lunchmeat"):
            base = 75 if name in ("TacticalBaconCan", "Honey") else 45
            return ("food", "Консервы и сухпайки", name, base)
        return ("food", "Снеки и овощи", name, 30)

    # 6. СТРОЙКА, БАЗА И ИНСТРУМЕНТЫ
    base_items = {
        "NailBox": ("Стройматериалы и замки", 180),
        "CombinationLock": ("Стройматериалы и замки", 250),
        "CombinationLock4": ("Стройматериалы и замки", 450),
        "DigitalCodeLock": ("Стройматериалы и замки", 900),
        "MetalPlate": ("Стройматериалы и замки", 160),
        "MetalWire": ("Стройматериалы и замки", 80),
        "BarbedWire": ("Стройматериалы и замки", 110),
        "Camonet": ("Стройматериалы и замки", 140),
        "PileOfWoodenPlanks": ("Стройматериалы и замки", 150),
        "PileOfBricks": ("Стройматериалы и замки", 150),
        "MortarMix": ("Стройматериалы и замки", 140),
        "Rope": ("Стройматериалы и замки", 45),
        "BurlapSack": ("Стройматериалы и замки", 40),
        "Netting": ("Стройматериалы и замки", 70),
        "XmasLights": ("Стройматериалы и замки", 120),
        "PowerGenerator": ("Электрика и свет", 450),
        "CableReel": ("Электрика и свет", 160),
        "Spotlight": ("Электрика и свет", 180),
        "BatteryCharger": ("Электрика и свет", 200),
        "Battery9V": ("Электрика и свет", 35),
        "Hatchet": ("Инструменты и ремонт", 90),
        "Hammer": ("Инструменты и ремонт", 85),
        "HandSaw": ("Инструменты и ремонт", 95),
        "Hacksaw": ("Инструменты и ремонт", 110),
        "Pliers": ("Инструменты и ремонт", 120),
        "Shovel": ("Инструменты и ремонт", 110),
        "FieldShovel": ("Инструменты и ремонт", 95),
        "Pickaxe": ("Инструменты и ремонт", 120),
        "SledgeHammer": ("Инструменты и ремонт", 150),
        "Crowbar": ("Инструменты и ремонт", 90),
        "Screwdriver": ("Инструменты и ремонт", 65),
        "Wrench": ("Инструменты и ремонт", 70),
        "PipeWrench": ("Инструменты и ремонт", 75),
        "LugWrench": ("Инструменты и ремонт", 75),
        "Blowtorch": ("Инструменты и ремонт", 160),
        "WeaponCleaningKit": ("Инструменты и ремонт", 140),
        "SewingKit": ("Инструменты и ремонт", 75),
        "LeatherSewingKit": ("Инструменты и ремонт", 95),
        "ElectronicRepairKit": ("Инструменты и ремонт", 110),
        "EpoxyPutty": ("Инструменты и ремонт", 110),
        "DuctTape": ("Инструменты и ремонт", 80),
        "Whetstone": ("Инструменты и ремонт", 65),
        "Lockpick": ("Инструменты и ремонт", 130),
        "CanOpener": ("Инструменты и ремонт", 40),
        "Matchbox": ("Инструменты и ремонт", 30),
        "PetrolLighter": ("Инструменты и ремонт", 45),
        "HuntingKnife": ("Холодное оружие и ножи", 95),
        "CombatKnife": ("Холодное оружие и ножи", 110),
        "FangeKnife": ("Холодное оружие и ножи", 120),
        "KukriKnife": ("Холодное оружие и ножи", 105),
        "Machete": ("Холодное оружие и ножи", 100),
        "CrudeMachete": ("Холодное оружие и ножи", 95),
        "OrientalMachete": ("Холодное оружие и ножи", 115),
        "FirefighterAxe": ("Холодное оружие и ножи", 160),
        "WoodAxe": ("Холодное оружие и ножи", 110),
    }
    if name in base_items:
        sub, base = base_items[name]
        return ("resources", sub, name, _round_price(base))

    # 7. СНАРЯЖЕНИЕ, БРОНЯ, РЮКЗАКИ И ПАЛАТКИ
    nav_items = {
        "GPSReceiver", "Rangefinder", "Binoculars", "Compass",
        "OrienteeringCompass", "ChernarusMap", "NVGHeadstrap",
        "PersonalRadio", "BaseRadio",
    }
    if name in nav_items:
        base = 220 if name in ("GPSReceiver", "Rangefinder", "NVGHeadstrap", "BaseRadio") else 70
        return ("gear", "Навигация и связь", name, _round_price(base))

    if xml_cat == "containers" or name == "SeaChest":
        if "Tent" in name:
            base = 1100 if ("Large" in name or "Car" in name) else 650
            return ("gear", "Палатки и схроны", name, base)
        if name in ("SeaChest", "AmmoBox"):
            return ("gear", "Палатки и схроны", name, 600 if name == "SeaChest" else 350)
        if "AliceBag" in name:
            return ("gear", "Рюкзаки и разгрузки", name, 650)
        if any(k in name for k in ("CoyoteBag", "MountainBag", "TortillaBag", "Attack2Bag", "HuntingBag")):
            return ("gear", "Рюкзаки и разгрузки", name, 380)
        if any(k in name for k in ("AssaultBag", "DryBag", "SmershBag", "DuffelBag", "CanvasBag")):
            return ("gear", "Рюкзаки и разгрузки", name, 210)
        return ("gear", "Рюкзаки и разгрузки", name, 110)

    if xml_cat == "clothes":
        if "PlateCarrierVest" in name:
            return ("gear", "Бронежилеты и шлемы", name, _round_price(750 * rarity_mult))
        if any(k in name for k in ("PlateCarrier", "HighCapacityVest", "SmershVest", "UKAssVest", "PressVest", "PoliceVest")):
            return ("gear", "Бронежилеты и шлемы", name, _round_price(260 * rarity_mult))
        if any(k in name for k in ("Mich2001", "GorkaHelmet", "BallisticHelmet", "ZSh3PilotHelmet", "Ssh68Helmet", "T56TankerHelmet", "TankerHelmet")):
            return ("gear", "Бронежилеты и шлемы", name, _round_price(320 * rarity_mult))
        if "Ghillie" in name:
            base = 850 if "Suit" in name else (550 if "Top" in name else 350)
            return ("gear", "Маскировка и химзащита", name, base)
        if any(k in name for k in ("NBC", "GasMask", "AirborneMask")):
            base = 240 if any(p in name for p in ("Jacket", "Pants", "GasMask", "AirborneMask")) else 130
            return ("gear", "Маскировка и химзащита", name, base)
        if any(u in usages for u in ("Military", "Hunting", "Police")):
            return ("gear", "Военная и охотничья форма", name, _round_price(150 * rarity_mult))
        if nominal >= 10:
            return ("gear", "Гражданская одежда", name, 65)

    return None


def seed_shop() -> None:
    xml_file = Path(TYPES_XML_PATH)
    if not xml_file.exists():
        raise FileNotFoundError(f"Файл {TYPES_XML_PATH} не найден!")

    tree = ET.parse(xml_file)
    root = tree.getroot()

    items_to_insert: list[tuple[str, str, str, str, int]] = []
    seen_classes: set[str] = set()

    for type_el in root.findall("type"):
        parsed = classify_and_price(type_el)
        if not parsed:
            continue
        cat_slug, subcat_name, classname, price = parsed
        if classname in seen_classes:
            continue
        seen_classes.add(classname)
        display_name = RU_NAMES.get(classname, classname.replace("_", " "))
        items_to_insert.append((cat_slug, subcat_name, display_name, classname, price))

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    cur = conn.cursor()

    # 1. Категории
    for slug, title, sort_order in CATEGORIES:
        cur.execute(
            """
            INSERT INTO shop_categories (slug, title, sort_order)
            VALUES (?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                title = excluded.title,
                sort_order = excluded.sort_order
            """,
            (slug, title, sort_order),
        )

    # 2. Подкатегории и товары (очищаем старый тестовый ассортимент перед заливкой)
    cur.execute("DELETE FROM shop_items")
    cur.execute("DELETE FROM shop_subcategories")

    subcat_cache: dict[tuple[str, str], int] = {}
    for cat_slug, subcat_name, display_name, classname, price in items_to_insert:
        key = (cat_slug, subcat_name)
        if key not in subcat_cache:
            cur.execute(
                "INSERT OR IGNORE INTO shop_subcategories (category, name) VALUES (?, ?)",
                (cat_slug, subcat_name),
            )
            cur.execute(
                "SELECT id FROM shop_subcategories WHERE category = ? AND name = ?",
                (cat_slug, subcat_name),
            )
            row = cur.fetchone()
            subcat_cache[key] = int(row[0])

        cur.execute(
            """
            INSERT INTO shop_items (category, subcategory_id, display_name, game_classname, price)
            VALUES (?, ?, ?, ?, ?)
            """,
            (cat_slug, subcat_cache[key], display_name, classname, price),
        )

    conn.commit()
    conn.close()
    print(
        f"Готово! Загружено категорий: {len(CATEGORIES)}, "
        f"подкатегорий: {len(subcat_cache)}, товаров: {len(items_to_insert)}."
    )


if __name__ == "__main__":
    seed_shop()

