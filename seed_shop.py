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

# Полный словарь русских названий для товаров из types.xml
RU_NAMES: dict[str, str] = {
    # ==================== ШТУРМОВОЕ ОРУЖИЕ ====================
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
    "SKS_Black": "Карабин СКС (Чёрный)",
    "SKS_Green": "Карабин СКС (Зелёный)",
    "SKS_Woodland": "Карабин СКС (Лесной камуфляж)",

    # ==================== СНАЙПЕРСКОЕ И ОХОТНИЧЬЕ ====================
    "SVD": "Снайперская винтовка СВД",
    "SVD_Wooden": "Снайперская винтовка СВД (Дерево)",
    "SV98": "Снайперская винтовка СВ-98",
    "Winchester70": "Винтовка Winchester Model 70",
    "Mosin9130": "Винтовка Мосина",
    "Mosin9130_Woodland": "Винтовка Мосина (Камуфляж)",
    "CZ550": "Карабин CZ 550",
    "CZ527": "Карабин CZ 527",
    "CZ527_Woodland": "Карабин CZ 527 (Камуфляж)",
    "Scout": "Винтовка Steyr Scout",
    "Scout_Chernarus": "Винтовка Steyr Scout (Чернарусь)",
    "SSG82": "Полицейская винтовка SSG 82",
    "B95": "Двуствольный штуцер Blaze B95",
    "Repeater": "Карабин Repeater",
    "Izh18": "Одностволка ИЖ-18",
    "Ruger1022": "Малокалиберный карабин Ruger 10/22",
    "Crossbow_Autumn": "Арбалет (Осень)",
    "Crossbow_Black": "Арбалет (Чёрный)",
    "Crossbow_Wood": "Арбалет (Дерево)",
    # ==================== ПП, ДРОБОВИКИ, ПИСТОЛЕТЫ ====================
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
    "Derringer_Grey": "Карманный пистолет Дерринджер",
    "Longhorn": "Охотничий пистолет Longhorn (.308)",
    "M79": "Гранатомёт M79 (40 мм)",

    # ==================== ОПТИКА И ПРИЦЕЛЫ ====================
    "ACOGOptic": "Оптический прицел ACOG 4x",
    "ACOGOptic_6x": "Оптический прицел ACOG 6x",
    "PSO1Optic": "Оптический прицел ПСО-1",
    "PSO11Optic": "Оптический прицел ПСО-1-1",
    "PSO6Optic": "Оптический прицел ПСО-6",
    "HuntingOptic": "Охотничий прицел Hunting Scope",
    "PUScopeOptic": "Оптический прицел ПУ",
    "SportingOptic": "Спортивный прицел (для Ruger 10/22)",
    "PistolOptic": "Пистолетный прицел (для Longhorn)",
    "MK4Optic_Black": "Снайперский прицел Marksman (Чёрный)",
    "MK4Optic_Green": "Снайперский прицел Marksman (Зелёный)",
    "MK4Optic_Tan": "Снайперский прицел Marksman (Песок)",
    "KazuarOptic": "Ночной прицел 1ПН51 «Казуар»",
    "StarlightOptic": "Ночной прицел Starlight",
    "KashtanOptic": "Коллиматорный прицел «Каштан»",
    "KobraOptic": "Коллиматорный прицел «Кобра»",
    "HoloOptic": "Голографический прицел Baraka",
    "M68Optic": "Коллиматорный прицел M68 CompM2",
    "M4_T3NRDSOptic": "Коллиматорный прицел RVN",
    "ReflexOptic": "Коллиматорный прицел Reflex",
    "FNP45_MRDSOptic": "Мини-коллиматор MRDS (на пистолет)",
    "BUISOptic": "Складной целик BUIS (M4)",
    "M4_CarryHandleOptic": "Ручка-целик Carry Handle (M4)",
    # ==================== ГЛУШИТЕЛИ И ОБВЕСЫ ====================
    "AK_Suppressor": "Глушитель для АК (Normalized)",
    "M4_Suppressor": "Глушитель для НАТО (Standardized)",
    "PistolSuppressor": "Пистолетный глушитель",
    "ImprovisedSuppressor": "Самодельный глушитель (из бутылки)",
    "MP5_Compensator": "Дульный тормоз-компенсатор MP5",
    "Mosin_Compensator": "Дульный компенсатор на Мосина",
    "AK_Bayonet": "Штык-нож для АК",
    "M9A1_Bayonet": "Штык-нож M9A1 (для M4/M16)",
    "Mosin_Bayonet": "Штык для винтовки Мосина",
    "SKS_Bayonet": "Штык для карабина СКС",
    "UniversalLight": "Тактический фонарь на оружие",
    "TLRLight": "Подствольный фонарь TLR (пистолет)",
    "AK_RailHndgrd": "Цевьё АК с планками RIS",
    "AK_RailHndgrd_Black": "Цевьё АК с планками RIS (Чёрное)",
    "AK_RailHndgrd_Green": "Цевьё АК с планками RIS (Зелёное)",
    "AK_PlasticHndgrd": "Пластиковое цевьё АК",
    "AK_WoodHndgrd": "Деревянное цевьё АК",
    "AK74_Hndgrd": "Цевьё АК-74",
    "AK_FoldingBttstck": "Складной приклад АК",
    "AK_FoldingBttstck_Black": "Складной приклад АК (Чёрный)",
    "AK_FoldingBttstck_Green": "Складной приклад АК (Зелёный)",
    "AK_PlasticBttstck": "Пластиковый приклад АК",
    "AK_PlasticBttstck_Black": "Пластиковый приклад АК (Чёрный)",
    "AK_PlasticBttstck_Green": "Пластиковый приклад АК (Зелёный)",
    "AK_WoodBttstck": "Деревянный приклад АК",
    "AK74_WoodBttstck": "Деревянный приклад АК-74",
    "AKS74U_Bttstck": "Рамочный приклад АКС-74У",
    "M4_RISHndgrd": "Цевьё M4 с планками RIS",
    "M4_RISHndgrd_Black": "Цевьё M4 RIS (Чёрное)",
    "M4_RISHndgrd_Green": "Цевьё M4 RIS (Зелёное)",
    "M4_MPHndgrd": "Цевьё M4 Magpul",
    "M4_PlasticHndgrd": "Пластиковое цевьё M4",
    "M4_CQBBttstck": "Приклад M4 CQB",
    "M4_MPBttstck": "Приклад M4 Magpul",
    "M4_OEBttstck": "Стандартный приклад M4",
    "Fal_FoldingBttstck": "Складной приклад FN FAL",
    "Fal_OeBttstck": "Стандартный приклад FN FAL",
    "MP5_PlasticHndgrd": "Пластиковое цевьё MP5",
    "MP5_RailHndgrd": "Цевьё MP5 с планками RIS",
    "MP5k_StockBttstck": "Складной приклад MP5-K",
    "PP19_Bttstck": "Складной приклад ПП-19 «Бизон»",
    "Saiga_Bttstck": "Складной приклад Сайга-12К",
    # ==================== ПАТРОНЫ ====================
    "AmmoBox_00buck_10rnd": "Пачка картечи 12 калибра (10 шт.)",
    "AmmoBox_12gaSlug_10Rnd": "Пачка пуль 12 калибра Slug (10 шт.)",
    "AmmoBox_12gaRubberSlug_10Rnd": "Пачка резиновых пуль 12 кал. (10 шт.)",
    "AmmoBox_22_50Rnd": "Пачка патронов .22 LR (50 шт.)",
    "AmmoBox_308Win_20Rnd": "Пачка патронов .308 Win (20 шт.)",
    "AmmoBox_308WinTracer_20Rnd": "Пачка трассеров .308 Win (20 шт.)",
    "AmmoBox_357_20Rnd": "Пачка патронов .357 Magnum (20 шт.)",
    "AmmoBox_380_35rnd": "Пачка патронов .380 ACP (35 шт.)",
    "AmmoBox_45ACP_25rnd": "Пачка патронов .45 ACP (25 шт.)",
    "AmmoBox_545x39_20Rnd": "Пачка патронов 5.45x39 мм (20 шт.)",
    "AmmoBox_545x39Tracer_20Rnd": "Пачка трассеров 5.45x39 мм (20 шт.)",
    "AmmoBox_556x45_20Rnd": "Пачка патронов 5.56x45 мм (20 шт.)",
    "AmmoBox_556x45Tracer_20Rnd": "Пачка трассеров 5.56x45 мм (20 шт.)",
    "AmmoBox_762x39_20Rnd": "Пачка патронов 7.62x39 мм (20 шт.)",
    "AmmoBox_762x39Tracer_20Rnd": "Пачка трассеров 7.62x39 мм (20 шт.)",
    "AmmoBox_762x54_20Rnd": "Пачка патронов 7.62x54R мм (20 шт.)",
    "AmmoBox_762x54Tracer_20Rnd": "Пачка трассеров 7.62x54R мм (20 шт.)",
    "AmmoBox_9x19_25rnd": "Пачка патронов 9x19 мм (25 шт.)",
    "AmmoBox_9x39_20Rnd": "Пачка патронов 9x39 мм (20 шт.)",
    "AmmoBox_9x39AP_20Rnd": "Пачка бронебойных 9x39 AP (20 шт.)",
    "Ammo_12gaPellets": "Картечь 12 калибра (россыпь)",
    "Ammo_12gaSlug": "Пули 12 калибра Slug (россыпь)",
    "Ammo_12gaRubberSlug": "Резиновые пули 12 кал. (россыпь)",
    "Ammo_22": "Патроны .22 LR (россыпь)",
    "Ammo_308Win": "Патроны .308 Win (россыпь)",
    "Ammo_308WinTracer": "Трассеры .308 Win (россыпь)",
    "Ammo_357": "Патроны .357 Magnum (россыпь)",
    "Ammo_380": "Патроны .380 ACP (россыпь)",
    "Ammo_45ACP": "Патроны .45 ACP (россыпь)",
    "Ammo_545x39": "Патроны 5.45x39 мм (россыпь)",
    "Ammo_545x39Tracer": "Трассеры 5.45x39 мм (россыпь)",
    "Ammo_556x45": "Патроны 5.56x45 мм (россыпь)",
    "Ammo_556x45Tracer": "Трассеры 5.56x45 мм (россыпь)",
    "Ammo_762x39": "Патроны 7.62x39 мм (россыпь)",
    "Ammo_762x39Tracer": "Трассеры 7.62x39 мм (россыпь)",
    "Ammo_762x54": "Патроны 7.62x54R мм (россыпь)",
    "Ammo_762x54Tracer": "Трассеры 7.62x54R мм (россыпь)",
    "Ammo_9x19": "Патроны 9x19 мм (россыпь)",
    "Ammo_9x39": "Патроны 9x39 мм (россыпь)",
    "Ammo_9x39AP": "Бронебойные 9x39 AP (россыпь)",
    "Ammo_HuntingBolt": "Охотничьи болты для арбалета",
    "Ammo_40mm_Explosive": "Выстрел 40 мм осколочный",
    "Ammo_40mm_Chemgas": "Выстрел 40 мм с хим. газом",
    "Ammo_40mm_Smoke_Black": "Выстрел 40 мм дымовой (Чёрный)",
    "Ammo_40mm_Smoke_Green": "Выстрел 40 мм дымовой (Зелёный)",
    "Ammo_40mm_Smoke_Red": "Выстрел 40 мм дымовой (Красный)",
    "Ammo_40mm_Smoke_White": "Выстрел 40 мм дымовой (Белый)",

    # ==================== МАГАЗИНЫ ====================
    "Mag_1911_7Rnd": "Магазин Colt 1911 (7 патр.)",
    "Mag_AK101_30Rnd": "Магазин АК-101 (30 патр.)",
    "Mag_AK74_30Rnd": "Магазин АК-74 (30 патр.)",
    "Mag_AK74_45Rnd": "Магазин АК-74 (45 патр.)",
    "Mag_AKM_30Rnd": "Магазин АКМ (30 патр.)",
    "Mag_AKM_30Rnd_Gold": "Магазин АКМ Золотой (30 патр.)",
    "Mag_AKM_Drum75Rnd": "Барабанный магазин АКМ (75 патр.)",
    "Mag_AKM_Drum75Rnd_Gold": "Барабан АКМ Золотой (75 патр.)",
    "Mag_AKM_Palm30Rnd": "Магазин АКМ US Palm (30 патр.)",
    "Mag_Aug_30Rnd": "Магазин Steyr AUG (30 патр.)",
    "Mag_CMAG_10Rnd": "Магазин C-MAG (10 патр.)",
    "Mag_CMAG_20Rnd": "Магазин C-MAG (20 патр.)",
    "Mag_CMAG_30Rnd": "Магазин C-MAG (30 патр.)",
    "Mag_CMAG_40Rnd": "Магазин C-MAG (40 патр.)",
    "Mag_CZ527_5rnd": "Магазин CZ 527 (5 патр.)",
    "Mag_CZ550_10Rnd": "Магазин CZ 550 (10 патр.)",
    "Mag_CZ61_20Rnd": "Магазин CZ 61 «Скорпион» (20 патр.)",
    "Mag_CZ75_15Rnd": "Магазин CZ 75 (15 патр.)",
    "Mag_Deagle_9rnd": "Магазин Desert Eagle (9 патр.)",
    "Mag_FAL_20Rnd": "Магазин FN FAL (20 патр.)",
    "Mag_FAMAS_25Rnd": "Магазин FAMAS (25 патр.)",
    "Mag_FNX45_15Rnd": "Магазин FNX-45 (15 патр.)",
    "Mag_Glock_15Rnd": "Магазин Glock 19 (15 патр.)",
    "Mag_IJ70_8Rnd": "Магазин ПМ ИЖ-70 (8 патр.)",
    "Mag_M14_10Rnd": "Магазин M14 (10 патр.)",
    "Mag_M14_20Rnd": "Магазин M14 (20 патр.)",
    "Mag_MKII_10Rnd": "Магазин Ruger MK II (10 патр.)",
    "Mag_MP5_15Rnd": "Магазин MP5 (15 патр.)",
    "Mag_MP5_30Rnd": "Магазин MP5 (30 патр.)",
    "Mag_P1_8Rnd": "Магазин Walther P1 (8 патр.)",
    "Mag_PM73_15Rnd": "Магазин PM-73 RAK (15 патр.)",
    "Mag_PM73_25Rnd": "Магазин PM-73 RAK (25 патр.)",
    "Mag_PP19_64Rnd": "Шнековый магазин ПП-19 (64 патр.)",
    "Mag_Ruger1022_15Rnd": "Магазин Ruger 10/22 (15 патр.)",
    "Mag_Ruger1022_30Rnd": "Магазин Ruger 10/22 (30 патр.)",
    "Mag_SSG82_5rnd": "Магазин SSG 82 (5 патр.)",
    "Mag_STANAG_30Rnd": "Магазин STANAG M4/M16 (30 патр.)",
    "Mag_STANAG_60Rnd": "Спаренный магазин STANAG (60 патр.)",
    "Mag_SV98_10Rnd": "Магазин СВ-98 (10 патр.)",
    "Mag_SVD_10Rnd": "Магазин СВД (10 патр.)",
    "Mag_Saiga_5Rnd": "Магазин Сайга-12К (5 патр.)",
    "Mag_Saiga_8Rnd": "Магазин Сайга-12К (8 патр.)",
    "Mag_Saiga_Drum20Rnd": "Барабан Сайга-12К (20 патр.)",
    "Mag_Scout_5Rnd": "Магазин Steyr Scout (5 патр.)",
    "Mag_UMP_25Rnd": "Магазин UMP45 (25 патр.)",
    "Mag_VAL_20Rnd": "Магазин АС «Вал» (20 патр.)",
    "Mag_VSS_10Rnd": "Магазин ВСС «Винторез» (10 патр.)",
    "Mag_Vikhr_30Rnd": "Магазин СР-3М «Вихрь» (30 патр.)",

    # ==================== ВЗРЫВЧАТКА И ГРАНАТЫ ====================
    "Plastic_Explosive": "Пластид (C4)",
    "ImprovisedExplosive": "Самодельное взрывное устройство (СВУ)",
    "RemoteDetonator": "Дистанционный взрыватель",
    "ClaymoreMine": "Противопехотная мина Claymore",
    "LandMineTrap": "Противопехотная мина ПМН",
    "M67Grenade": "Осколочная граната M67",
    "RGD5Grenade": "Осколочная граната РГД-5",
    "FlashGrenade": "Светошумовая граната M84",
    "M18SmokeGrenade_Green": "Дымовая граната M18 (Зелёная)",
    "M18SmokeGrenade_Purple": "Дымовая граната M18 (Фиолетовая)",
    "M18SmokeGrenade_Red": "Дымовая граната M18 (Красная)",
    "M18SmokeGrenade_White": "Дымовая граната M18 (Белая)",
    "M18SmokeGrenade_Yellow": "Дымовая граната M18 (Жёлтая)",
    "RDG2SmokeGrenade_Black": "Дымовая шашка РДГ-2 (Чёрная)",
    "RDG2SmokeGrenade_White": "Дымовая шашка РДГ-2 (Белая)",
    # ==================== МЕДИЦИНА ====================
    "BandageDressing": "Стерильный бинт",
    "SalineBag": "Пакет физраствора (Saline Bag)",
    "SalineBagIV": "Капельница с физраствором (Saline IV)",
    "BloodBagEmpty": "Пустой пакет для забора крови",
    "BloodTestKit": "Тест-набор группы крови",
    "StartKitIV": "Система переливания (Start Kit IV)",
    "TetracyclineAntibiotics": "Антибиотики Тетрациклин",
    "CharcoalTablets": "Активированный уголь",
    "PainkillerTablets": "Обезболивающие таблетки (Кодеин)",
    "VitaminBottle": "Мультивитамины",
    "ChelatingTablets": "Хелатирующие таблетки (от отравления)",
    "Epinephrine": "Адреналин (Эпинефрин)",
    "Morphine": "Морфин (автоинъектор)",
    "AntiChemInjector": "Антидот PO-X (инжектор)",
    "DisinfectantAlcohol": "Медицинский спирт (дезинфекция)",
    "DisinfectantSpray": "Антисептический спрей",
    "IodineTincture": "Настойка йода",
    "Thermometer": "Медицинский термометр",
    "FirstAidKit": "Аптечка первой помощи (кейс)",
    "PurificationTablets": "Таблетки для очистки воды (Хлор)",

    # ==================== ЕДА, НАПИТКИ И СЕМЕНА ====================
    "WaterBottle": "Пластиковая бутылка воды",
    "Canteen": "Армейская фляга",
    "SodaCan_Cola": "Газировка Nota-Cola",
    "SodaCan_Fronta": "Газировка Fronta",
    "SodaCan_Kvass": "Банка Кваса",
    "SodaCan_Pipsi": "Газировка Pipsi",
    "SodaCan_Spite": "Газировка Spite",
    "TacticalBaconCan": "Армейский бекон (Tactical Bacon)",
    "BakedBeansCan": "Консервированная фасоль",
    "PeachesCan": "Консервированные персики",
    "PorkCan": "Консервированная свинина",
    "SpaghettiCan": "Консервированные спагетти",
    "SardinesCan": "Консервы «Сардины»",
    "TunaCan": "Консервы «Тунец»",
    "CatFoodCan": "Кошачьи консервы",
    "DogFoodCan": "Собачьи консервы",
    "UnknownFoodCan": "Консервы без этикетки",
    "BrisketSpread": "Мясной паштет Brisket",
    "Pajka": "Паштет «Пайка»",
    "Pate": "Печёночный паштет",
    "Lunchmeat": "Консервированная ветчина (Lunchmeat)",
    "Honey": "Банка мёда",
    "Marmalade": "Банка джема (Marmalade)",
    "Rice": "Пачка риса",
    "PowderedMilk": "Сухое молоко",
    "BoxCerealCrunchin": "Хлопья Crunchin Crisps",
    "Chips": "Пачка чипсов",
    "Crackers": "Крекеры / Галеты",
    "SaltySticks": "Солёные палочки",
    "Zagorky": "Батончик Zagorky",
    "ZagorkyChocolate": "Шоколадный батончик Zagorky",
    "ZagorkyPeanuts": "Батончик Zagorky с арахисом",
    "Achar": "Маринованные овощи (Achar)",
    "GreenBellPepper": "Зелёный болгарский перец",
    "Tomato": "Спелый помидор",
    "Zucchini": "Свежий кабачок",
    "PepperSeedsPack": "Пачка семян перца",
    "PotatoSeed": "Клубень картофеля (для посадки)",
    "PumpkinSeedsPack": "Пачка семян тыквы",
    "TomatoSeedsPack": "Пачка семян томатов",
    "ZucchiniSeedsPack": "Пачка семян кабачков",

    # ==================== СТРОЙКА, БАЗА И ИНСТРУМЕНТЫ ====================
    "NailBox": "Коробка гвоздей (70 шт.)",
    "CombinationLock": "Кодовый замок (3 цифры)",
    "CombinationLock4": "Кодовый замок (4 цифры)",
    "DigitalCodeLock": "Электронный кодовый замок",
    "MetalPlate": "Лист металла (Metal Plate)",
    "MetalWire": "Металлическая проволока",
    "BarbedWire": "Колючая проволока",
    "Camonet": "Маскировочная сеть (Camonet)",
    "PileOfWoodenPlanks": "Стопка досок",
    "Rope": "Верёвка",
    "BurlapSack": "Мешковина",
    "Netting": "Маскировочная сетка (рулон)",
    "XmasLights": "Гирлянда для базы",
    "PowerGenerator": "Бензиновый генератор",
    "CableReel": "Кабельная катушка (удлинитель)",
    "Spotlight": "Строительный прожектор",
    "BatteryCharger": "Зарядное устройство для АКБ",
    "Battery9V": "Батарейка 9V («Крона»)",
    "Hatchet": "Топорик (Hatchet)",
    "Hammer": "Молоток",
    "HandSaw": "Ручная ножовка по дереву",
    "Hacksaw": "Ножовка по металлу",
    "Pliers": "Плоскогубцы (для стройки)",
    "Shovel": "Совковая лопата",
    "FieldShovel": "Сапёрная лопатка",
    "Pickaxe": "Кирка",
    "SledgeHammer": "Кувалда",
    "Crowbar": "Лом (Монтировка)",
    "Screwdriver": "Отвёртка",
    "Wrench": "Гаечный ключ",
    "PipeWrench": "Разводной трубный ключ",
    "LugWrench": "Баллонный ключ",
    "Blowtorch": "Газовая горелка (паяльная лампа)",
    "WeaponCleaningKit": "Набор для чистки оружия",
    "SewingKit": "Швейный набор",
    "LeatherSewingKit": "Набор скорняка (ремонт кожи/брони)",
    "ElectronicRepairKit": "Набор для ремонта электроники",
    "EpoxyPutty": "Эпоксидная шпатлёвка",
    "DuctTape": "Армированный скотч",
    "Whetstone": "Точильный камень",
    "Lockpick": "Отмычка",
    "CanOpener": "Консервный нож",
    "Matchbox": "Коробок спичек",
    "PetrolLighter": "Бензиновая зажигалка",
    "PortableGasStove": "Походная газовая горелка",
    "PortableGasLamp": "Газовая лампа",
    "LargeGasCanister": "Большой газовый баллон",
    "MediumGasCanister": "Средний газовый баллон",
    "SmallGasCanister": "Малый газовый баллон",
    "Pot": "Походная кастрюля",
    "FryingPan": "Сковорода",
    "Tripod": "Тренога для костра",
    "BearTrap": "Медвежий капкан",
    "FishingRod": "Удочка",
    "Hook": "Рыболовный крючок",
    "Jig": "Блесна",
    "HuntingKnife": "Охотничий нож",
    "CombatKnife": "Боевой нож",
    "FangeKnife": "Тактический нож Fange",
    "KukriKnife": "Нож Кукри",
    "Machete": "Мачете",
    "CrudeMachete": "Самодельное мачете",
    "OrientalMachete": "Восточное мачете",
    "FirefighterAxe": "Пожарный топор",
    "WoodAxe": "Топор лесоруба",
    # ==================== НАВИГАЦИЯ, ПАЛАТКИ, БОЧКИ ====================
    "NVGoggles": "Прибор ночного видения (ПНВ)",
    "NVGHeadstrap": "Ремешок для ПНВ на голову",
    "GPSReceiver": "GPS-навигатор",
    "Rangefinder": "Лазерный дальномер",
    "Binoculars": "Бинокль",
    "Compass": "Армейский компас",
    "OrienteeringCompass": "Спортивный компас",
    "ChernarusMap": "Туристическая карта Черноруси",
    "PersonalRadio": "Портативная рация",
    "BaseRadio": "Полевая рация (Base Radio)",
    "Megaphone": "Мегафон (громкоговоритель)",
    "Headtorch_Black": "Налобный фонарь (Чёрный)",
    "Headtorch_Grey": "Налобный фонарь (Серый)",
    "Flashlight": "Ручной фонарик",
    "Roadflare": "Сигнальный фальшфейер",
    "Heatpack": "Химическая грелка",
    "PunchedCard": "Перфокарта доступа в бункер",
    "SeaChest": "Морской сундук",
    "AmmoBox": "Армейский цинк для патронов",
    "SmallProtectorCase": "Защитный кейс (Protector Case)",
    "Barrel_Blue": "Бочка (Синяя)",
    "Barrel_Green": "Бочка (Зелёная)",
    "Barrel_Red": "Бочка (Красная)",
    "Barrel_Yellow": "Бочка (Жёлтая)",
    "LargeTent": "Большая армейская палатка",
    "CarTent": "Автомобильная палатка",
    "MediumTent": "Средняя туристическая палатка",
    "MediumTent_Green": "Средняя палатка (Зелёная)",
    "MediumTent_Orange": "Средняя палатка (Оранжевая)",
    "PartyTent": "Большой шатёр (Белый)",
    "PartyTent_Blue": "Большой шатёр (Синий)",
    "PartyTent_Brown": "Большой шатёр (Коричневый)",
    "PartyTent_Lunapark": "Большой шатёр (Лунапарк)",

    # ==================== РЮКЗАКИ И СУМКИ ====================
    "AliceBag_Black": "Полевой рюкзак ALICE (Чёрный)",
    "AliceBag_Camo": "Полевой рюкзак ALICE (Камуфляж)",
    "AliceBag_Green": "Полевой рюкзак ALICE (Зелёный)",
    "Attack2Bag_Green": "Рейдовый рюкзак Attack 2 (Зелёный)",
    "Attack2Bag_Ttsko": "Рейдовый рюкзак Attack 2 (TTsKO)",
    "CoyoteBag_Brown": "Тактический рюкзак Coyote (Коричневый)",
    "CoyoteBag_Green": "Тактический рюкзак Coyote (Зелёный)",
    "TortillaBag": "Тактический рюкзак Tortilla",
    "MountainBag_Blue": "Горный рюкзак (Синий)",
    "MountainBag_Green": "Горный рюкзак (Зелёный)",
    "MountainBag_Orange": "Горный рюкзак (Оранжевый)",
    "MountainBag_Red": "Горный рюкзак (Красный)",
    "HuntingBag": "Охотничий рюкзак",
    "AssaultBag_Black": "Штурмовой рюкзак (Чёрный)",
    "AssaultBag_Green": "Штурмовой рюкзак (Зелёный)",
    "AssaultBag_Ttsko": "Штурмовой рюкзак (TTsKO)",
    "SmershBag": "Боевой ранец «Смерш»",
    "DryBag_Black": "Герморюкзак (Чёрный)",
    "DryBag_Green": "Герморюкзак (Зелёный)",
    "TaloonBag_Green": "Туристический рюкзак Taloon (Зелёный)",
    "TaloonBag_Blue": "Туристический рюкзак Taloon (Синий)",
    "DuffelBagSmall_Camo": "Армейский баул (Камуфляж)",
    "DuffelBagSmall_Green": "Дорожный баул (Зелёный)",
    "DuffelBagSmall_Medical": "Медицинский баул",
    "CanvasBag_Olive": "Брезентовый рюкзак (Олива)",
    "CanvasBag_Medical": "Медицинский рюкзак",
    "ArmyPouch_Black": "Армейский подсумок (Чёрный)",
    "ArmyPouch_Camo": "Армейский подсумок (Камуфляж)",
    "ArmyPouch_Green": "Армейский подсумок (Зелёный)",
    "HipPack_Black": "Поясная сумка (Чёрная)",
    "HipPack_Green": "Поясная сумка (Зелёная)",
    "HipPack_Medical": "Поясная аптечка",

    # ==================== БРОНЯ, РАЗГРУЗКИ И ШЛЕМЫ ====================
    "PlateCarrierVest": "Бронежилет с плитами (Песок)",
    "PlateCarrierVest_Black": "Бронежилет с плитами (Чёрный)",
    "PlateCarrierVest_Camo": "Бронежилет с плитами (Камуфляж)",
    "PlateCarrierVest_Green": "Бронежилет с плитами (Зелёный)",
    "PlateCarrierPouches": "Подсумки на плитоносец (Песок)",
    "PlateCarrierPouches_Camo": "Подсумки на плитоносец (Камуфляж)",
    "PlateCarrierHolster": "Кобура на плитоносец (Песок)",
    "PlateCarrierHolster_Camo": "Кобура на плитоносец (Камуфляж)",
    "PressVest_Blue": "Бронежилет прессы (Синий)",
    "PressVest_LightBlue": "Бронежилет прессы (Голубой)",
    "PoliceVest": "Полицейский бронежилет",
    "HighCapacityVest_Black": "Тактический жилет High Capacity (Чёрный)",
    "HighCapacityVest_Olive": "Тактический жилет High Capacity (Олива)",
    "SmershVest": "Разгрузочная система «Смерш»",
    "UKAssVest_Black": "Разгрузочный жилет UK (Чёрный)",
    "UKAssVest_Camo": "Разгрузочный жилет UK (Камуфляж)",
    "UKAssVest_Khaki": "Разгрузочный жилет UK (Хаки)",
    "UKAssVest_Olive": "Разгрузочный жилет UK (Олива)",
    "ChestRigVest_Khaki": "Нагрудник Chest Rig (Хаки)",
    "ChestRigVest_Olive": "Нагрудник Chest Rig (Олива)",
    "HuntingVest": "Охотничий разгрузочный жилет",
    "MilitaryBelt": "Тактический ремень",
    "ChestHolster": "Нагрудная кобура",
    "NylonKnifeSheath": "Нейлоновые ножны на пояс",
    "Mich2001Helmet": "Тактический шлем MICH 2001",
    "GorkaHelmet": "Штурмовой шлем «Алтын» (Горка)",
    "GorkaHelmetVisor": "Забрало для шлема «Алтын»",
    "BallisticHelmet_Black": "Баллистический шлем (Чёрный)",
    "BallisticHelmet_Green": "Баллистический шлем (Зелёный)",
    "BallisticHelmet_BDU": "Баллистический шлем (BDU)",
    "BallisticHelmet_UN": "Баллистический шлем (ООН)",
    "BallisticHelmet_Woodland": "Баллистический шлем (Woodland)",
    "ZSh3PilotHelmet": "Шлем пилота ЗШ-3",
    "T56TankerHelmet_Olive": "Шлемофон танкиста (Олива)",
    "T56TankerHelmet_Tan": "Шлемофон танкиста (Песок)",
    "TankerHelmet": "Шлемофон танкиста (Чёрный)",
    "Ssh68Helmet": "Стальной шлем СШ-68",

    # ==================== МАСКИРОВКА И ХИМЗАЩИТА ====================
    "GhillieSuit_Mossy": "Маскхалат «Леший» полный (Мох)",
    "GhillieSuit_Tan": "Маскхалат «Леший» полный (Песок)",
    "GhillieSuit_Woodland": "Маскхалат «Леший» полный (Лес)",
    "GhillieTop_Mossy": "Накидка «Леший» (Мох)",
    "GhillieTop_Tan": "Накидка «Леший» (Песок)",
    "GhillieTop_Woodland": "Накидка «Леший» (Лес)",
    "GhillieHood_Mossy": "Капюшон «Леший» (Мох)",
    "GhillieHood_Tan": "Капюшон «Леший» (Песок)",
    "GhillieHood_Woodland": "Капюшон «Леший» (Лес)",
    "GhillieBushrag_Mossy": "Плечевая накидка «Леший» (Мох)",
    "GhillieAtt_Mossy": "Обмотка оружия «Леший» (Мох)",
    "GhillieAtt_Tan": "Обмотка оружия «Леший» (Песок)",
    "GhillieAtt_Woodland": "Обмотка оружия «Леший» (Лес)",
    "GasMask": "Военный противогаз",
    "GP5GasMask": "Противогаз ГП-5",
    "AirborneMask": "Респираторный противогаз",
    "GasMask_Filter": "Фильтр для противогаза",
    "NBCJacketGray": "Куртка химзащиты ОЗК (Серая)",
    "NBCJacketYellow": "Куртка химзащиты ОЗК (Жёлтая)",
    "NBCPantsGray": "Штаны химзащиты ОЗК (Серые)",
    "NBCPantsYellow": "Штаны химзащиты ОЗК (Жёлтые)",
    "NBCHoodGray": "Капюшон химзащиты ОЗК (Серый)",
    "NBCHoodYellow": "Капюшон химзащиты ОЗК (Жёлтый)",
    "NBCGlovesGray": "Перчатки химзащиты ОЗК (Серые)",
    "NBCGlovesYellow": "Перчатки химзащиты ОЗК (Жёлтые)",
    "NBCBootsGray": "Бахилы химзащиты ОЗК (Серые)",
    "NBCBootsYellow": "Бахилы химзащиты ОЗК (Жёлтые)",

    # ==================== ВОЕННАЯ И ОХОТНИЧЬЯ ФОРМА ====================
    "GorkaEJacket_Autumn": "Куртка «Горка» (Осень)",
    "GorkaEJacket_Flat": "Куртка «Горка» (Хаки)",
    "GorkaEJacket_PautRev": "Куртка «Горка» (Паутина)",
    "GorkaEJacket_Summer": "Куртка «Горка» (Лето)",
    "GorkaPants_Autumn": "Штаны «Горка» (Осень)",
    "GorkaPants_Flat": "Штаны «Горка» (Хаки)",
    "GorkaPants_PautRev": "Штаны «Горка» (Паутина)",
    "GorkaPants_Summer": "Штаны «Горка» (Лето)",
    "M65Jacket_Black": "Полевая куртка M65 (Чёрная)",
    "M65Jacket_Khaki": "Полевая куртка M65 (Хаки)",
    "M65Jacket_Olive": "Полевая куртка M65 (Олива)",
    "M65Jacket_Tan": "Полевая куртка M65 (Песок)",
    "BDUJacket": "Китель BDU",
    "BDUPants": "Брюки BDU",
    "TTsKOJacket_Camo": "Куртка TTsKO (Камуфляж)",
    "TTSKOPants": "Брюки TTsKO (Камуфляж)",
    "USMCJacket_Woodland": "Куртка морпеха USMC (Woodland)",
    "USMCPants_Woodland": "Брюки морпеха USMC (Woodland)",
    "TacticalShirt_Black": "Тактическая рубаха (Чёрная)",
    "TacticalShirt_Grey": "Тактическая рубаха (Серая)",
    "TacticalShirt_Olive": "Тактическая рубаха (Олива)",
    "TacticalShirt_Tan": "Тактическая рубаха (Песок)",
    "HuntingJacket_Autumn": "Охотничья куртка (Осень)",
    "HuntingJacket_Brown": "Охотничья куртка (Коричневая)",
    "HuntingJacket_Summer": "Охотничья куртка (Лето)",
    "HuntingJacket_Winter": "Охотничья куртка (Зима)",
    "HunterPants_Autumn": "Охотничьи штаны (Осень)",
    "HunterPants_Brown": "Охотничьи штаны (Коричневые)",
    "HunterPants_Summer": "Охотничьи штаны (Лето)",
    "HunterPants_Winter": "Охотничьи штаны (Зима)",
    "CombatBoots_Black": "Боевые берцы (Чёрные)",
    "CombatBoots_Beige": "Боевые берцы (Песок)",
    "CombatBoots_Brown": "Боевые берцы (Коричневые)",
    "CombatBoots_Green": "Боевые берцы (Зелёные)",
    "CombatBoots_Grey": "Боевые берцы (Серые)",
    "JungleBoots_Beige": "Берцы для джунглей (Песок)",
    "JungleBoots_Black": "Берцы для джунглей (Чёрные)",
    "JungleBoots_Brown": "Берцы для джунглей (Коричневые)",
    "JungleBoots_Green": "Берцы для джунглей (Зелёные)",
    "JungleBoots_Olive": "Берцы для джунглей (Олива)",
    "MilitaryBoots_Beige": "Армейские сапоги (Песок)",
    "MilitaryBoots_Black": "Армейские сапоги (Чёрные)",
    "MilitaryBoots_Brown": "Армейские сапоги (Коричневые)",
    "TTSKOBoots": "Берцы TTsKO",
    "TacticalGloves_Black": "Тактические перчатки (Чёрные)",
    "TacticalGloves_Beige": "Тактические перчатки (Песок)",
    "TacticalGloves_Green": "Тактические перчатки (Зелёные)",
    "OMNOGloves_Brown": "Штурмовые перчатки OMNO (Коричневые)",
    "OMNOGloves_Gray": "Штурмовые перчатки OMNO (Серые)",
    "TacticalGoggles": "Тактические защитные очки",
    "BalaclavaMask_Black": "Балаклава (Чёрная)",
    "BalaclavaMask_Blackskull": "Балаклава с черепом",
    "BalaclavaMask_BDU": "Балаклава (Камуфляж BDU)",
    "BalaclavaMask_Green": "Балаклава (Зелёная)",
    "Balaclava3Holes_Black": "Балаклава с 3 прорезями (Чёрная)",
    "Balaclava3Holes_Green": "Балаклава с 3 прорезями (Зелёная)",

    # ==================== АВТОЗАПЧАСТИ ====================
    "CarBattery": "Автомобильный аккумулятор (12V)",
    "TruckBattery": "Грузовой аккумулятор (24V)",
    "CarRadiator": "Автомобильный радиатор",
    "SparkPlug": "Свеча зажигания",
    "GlowPlug": "Свеча накаливания (для грузовика)",
    "TireRepairKit": "Ремнабор для шин",
    "HeadlightH7_Box": "Коробка лампочек H7 (фары)",
    "CanisterGasoline": "Канистра для бензина (20 л)",
    "CivSedanWheel": "Колесо для «Ольги» (Civilian Sedan)",
    "HatchbackWheel": "Колесо для «Нивы» (Offroad 4x4)",
    "Hatchback_02_Wheel": "Колесо для «Гюнтера» (Hatchback 02)",
    "Sedan_02_Wheel": "Колесо для «Сарки» (Sedan 02)",
    "Offroad_02_Wheel": "Колесо для «Хаммера» (Humvee)",
    "Truck_01_Wheel": "Переднее колесо грузовика M3S",
    "Truck_01_WheelDouble": "Заднее спаренное колесо M3S",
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

_COLOR_MAP: dict[str, str] = {
    "Black": "Чёрный", "White": "Белый", "Green": "Зелёный", "Olive": "Олива",
    "Blue": "Синий", "LightBlue": "Голубой", "NavyBlue": "Тёмно-синий", "Darkblue": "Тёмно-синий",
    "SkyBlue": "Небесно-голубой", "Red": "Красный", "Maroon": "Бордовый", "Crimson": "Малиновый",
    "Pink": "Розовый", "Violet": "Фиолетовый", "Yellow": "Жёлтый", "Orange": "Оранжевый",
    "Brown": "Коричневый", "DarkBrown": "Тёмно-коричневый", "Beige": "Бежевый", "Tan": "Песочный",
    "Khaki": "Хаки", "Grey": "Серый", "Gray": "Серый", "DarkGrey": "Тёмно-серый", "LightGrey": "Светло-серый",
    "Camo": "Камуфляж", "Woodland": "Лесной камуфляж", "Desert": "Пустынный камуфляж",
    "Winter": "Зимний камуфляж", "Autumn": "Осень", "Summer": "Лето", "Spring": "Весна",
    "Gold": "Золотой", "Mossy": "Мох", "Ttsko": "TTsKO", "BDU": "BDU",
    "BlackCheck": "Чёрная клетка", "BlueCheck": "Синяя клетка", "BrownCheck": "Коричневая клетка",
    "GreenCheck": "Зелёная клетка", "GreyCheck": "Серая клетка", "RedCheck": "Красная клетка",
    "WhiteCheck": "Белая клетка", "Blackpattern": "Чёрный узор", "Camopattern": "Камуфляжный узор",
    "Greenpattern": "Зелёный узор", "Redpattern": "Красный узор", "Polkapattern": "В горошек",
    "Medical": "Медицинский", "Police": "Полицейский", "UN": "ООН",
}

_BASE_TYPE_MAP: dict[str, str] = {
    "Hoodie": "Толстовка", "Sweater": "Свитер", "Shirt": "Рубашка", "ShortSleeveShirt": "Рубашка с коротким рукавом",
    "TShirt": "Футболка", "TrackSuitJacket": "Олимпийка спортивная", "TrackSuitPants": "Спортивные штаны",
    "Jeans": "Джинсы", "ShortJeans": "Джинсовые шорты", "CargoPants": "Штаны карго",
    "CanvasPants": "Брезентовые штаны", "CanvasPantsMidi": "Бриджи", "Breeches": "Бриджи",
    "SlacksPants": "Классические брюки", "JumpsuitJacket": "Рабочая куртка", "JumpsuitPants": "Рабочие штаны",
    "BomberJacket": "Куртка-бомбер", "QuiltedJacket": "Стёганая куртка", "HikingJacket": "Туристическая куртка",
    "Raincoat": "Дождевик", "WoolCoat": "Шерстяное пальто", "RidersJacket": "Кожаная косуха",
    "ManSuit": "Мужской пиджак", "WomanSuit": "Женский пиджак", "Blouse": "Блузка",
    "MiniDress": "Платье", "Skirt": "Юбка", "MedicalScrubsShirt": "Медицинская рубашка",
    "MedicalScrubsPants": "Медицинские штаны", "MedicalScrubsHat": "Медицинская шапочка",
    "ParamedicJacket": "Куртка парамедика", "ParamedicPants": "Штаны парамедика",
    "FirefighterJacket": "Куртка пожарного", "FirefightersPants": "Штаны пожарного",
    "FirefightersHelmet": "Каска пожарного", "PoliceJacket": "Полицейская куртка",
    "PolicePants": "Полицейские штаны", "PoliceJacketOrel": "Куртка спецназа «Орёл»",
    "PolicePantsOrel": "Штаны спецназа «Орёл»", "PrisonUniformJacket": "Тюремная роба (верх)",
    "PrisonUniformPants": "Тюремные штаны", "GulagJacket": "Телогрейка",
    "LabCoat": "Лабораторный халат", "NurseDress": "Форма медсестры",
    "BaseballCap": "Бейсболка", "BeanieHat": "Вязаная шапка", "BoonieHat": "Панама",
    "FlatCap": "Кепка-восьмиклинка", "RadarCap": "Кепка с козырьком", "Ushanka": "Шапка-ушанка",
    "SherpaHat": "Зимняя шапка с ушами", "ZmijovkaCap": "Шапка «Змиёвка»", "WinterCoif": "Подшлемник утеплённый",
    "CowboyHat": "Ковбойская шляпа", "MilitaryBeret": "Военный берет", "MilitaryCap": "Военная кепка",
    "OKZKCap": "Полевая кепка ОКЗК", "Bandana": "Бандана", "Shemag": "Арафатка (Шемаг)",
    "BalaclavaMask": "Балаклава", "Balaclava3Holes": "Балаклава с 3 прорезями",
    "MotoHelmet": "Мотошлем", "DarkMotoHelmet": "Мотошлем с тёмным визором",
    "DirtBikeHelmet": "Кроссовый мотошлем", "SkateHelmet": "Защитный шлем",
    "HockeyHelmet": "Хоккейный шлем", "ConstructionHelmet": "Строительная каска",
    "Sneakers": "Кеды", "AthleticShoes": "Кроссовки", "JoggingShoes": "Беговые кроссовки",
    "HikingBoots": "Туристические ботинки", "HikingBootsLow": "Полуботинки туристические",
    "WorkingBoots": "Рабочие ботинки", "Wellies": "Резиновые сапоги",
    "DressShoes": "Классические туфли", "SandalsShoes": "Сандалии",
    "TraditionalBoots": "Кожаные сапоги", "MilitaryBoots": "Армейские ботинки",
    "WorkingGloves": "Рабочие перчатки", "WoolGloves": "Шерстяные перчатки",
    "WoolGlovesFingerless": "Перчатки без пальцев", "PaddedGloves": "Утеплённые перчатки",
    "SurgicalGloves": "Медицинские перчатки", "SportGlasses": "Спортивные очки",
    "AviatorGlasses": "Очки-авиаторы", "DesignerGlasses": "Дизайнерские очки",
    "ThickFramesGlasses": "Очки в толстой оправе", "ThinFramesGlasses": "Очки в тонкой оправе",
    "TaloonBag": "Туристический рюкзак Taloon", "DryBag": "Герморюкзак",
    "MountainBag": "Горный рюкзак", "AssaultBag": "Штурмовой рюкзак",
    "ChildBag": "Школьный рюкзак", "Slingbag": "Сумка через плечо",
    "WaterproofBag": "Водонепроницаемый мешок", "Bear": "Плюшевый мишка (контейнер)",
    "AlarmClock": "Будильник", "Chemlight": "Химический источник света (ХИС)",
    "LinenVest": "Льняной жилет", "EyeMask": "Маска для сна",
}

def translate_classname(classname: str) -> str:
    if classname in RU_NAMES:
        return RU_NAMES[classname]
    parts = classname.split("_")
    base = parts[0]
    if base in _BASE_TYPE_MAP:
        ru_base = _BASE_TYPE_MAP[base]
        if len(parts) > 1:
            suffix = "_".join(parts[1:])
            ru_color = _COLOR_MAP.get(suffix) or _COLOR_MAP.get(parts[-1], suffix)
            return f"{ru_base} ({ru_color})"
        return ru_base
    return classname.replace("_", " ")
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
    # Пропускаем неиспользуемые расцветки гражданской одежды с nominal=0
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
                return None  # Не засоряем магазин ржавыми деталями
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
        "PortableGasStove": ("Инструменты и ремонт", 120),
        "PortableGasLamp": ("Инструменты и ремонт", 85),
        "LargeGasCanister": ("Инструменты и ремонт", 95),
        "MediumGasCanister": ("Инструменты и ремонт", 70),
        "SmallGasCanister": ("Инструменты и ремонт", 50),
        "Pot": ("Инструменты и ремонт", 110),
        "FryingPan": ("Инструменты и ремонт", 80),
        "Tripod": ("Инструменты и ремонт", 65),
        "BearTrap": ("Инструменты и ремонт", 180),
        "FishingRod": ("Инструменты и ремонт", 85),
        "Hook": ("Инструменты и ремонт", 25),
        "Jig": ("Инструменты и ремонт", 30),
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
        "PersonalRadio", "BaseRadio", "Megaphone",
        "Headtorch_Black", "Headtorch_Grey", "Flashlight", "Roadflare", "Heatpack",
    }
    if name in nav_items:
        base = 220 if name in ("GPSReceiver", "Rangefinder", "NVGHeadstrap", "BaseRadio") else 70
        return ("gear", "Навигация и связь", name, _round_price(base))

    if xml_cat == "containers" or name in ("SeaChest", "Barrel_Blue", "Barrel_Green", "Barrel_Red", "Barrel_Yellow"):
        if "Tent" in name:
            base = 1100 if ("Large" in name or "Car" in name or "Party" in name) else 650
            return ("gear", "Палатки и схроны", name, base)
        if name in ("SeaChest", "AmmoBox") or name.startswith("Barrel_"):
            base = 750 if name.startswith("Barrel_") else (600 if name == "SeaChest" else 350)
            return ("gear", "Палатки и схроны", name, base)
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
        if any(k in name for k in ("PlateCarrier", "HighCapacityVest", "SmershVest", "UKAssVest", "PressVest", "PoliceVest", "ChestRigVest", "HuntingVest")):
            return ("gear", "Бронежилеты и шлемы", name, _round_price(260 * rarity_mult))
        if any(k in name for k in ("Mich2001", "GorkaHelmet", "BallisticHelmet", "ZSh3PilotHelmet", "Ssh68Helmet", "T56TankerHelmet", "TankerHelmet")):
            return ("gear", "Бронежилеты и шлемы", name, _round_price(320 * rarity_mult))
        if "Ghillie" in name:
            base = 850 if "Suit" in name else (550 if "Top" in name else 350)
            return ("gear", "Маскировка и химзащита", name, base)
        if any(k in name for k in ("NBC", "GasMask", "GP5GasMask", "AirborneMask")):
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
        display_name = translate_classname(classname)
        items_to_insert.append((cat_slug, subcat_name, display_name, classname, price))

    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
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

    # 2. Подкатегории и товары (очищаем старый ассортимент перед заливкой)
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
async def seed_shop_if_empty(db, xml_path: str = TYPES_XML_PATH) -> int:
    """Наполняет категории, подкатегории и товары при первом запуске на пустой витрине."""
    cur = await db.execute("SELECT COUNT(*) AS cnt FROM shop_items")
    row = await cur.fetchone()
    if row and int(row["cnt"]) > 0:
        return 0

    xml_file = Path(xml_path)
    if not xml_file.exists():
        return 0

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
        display_name = translate_classname(classname)
        items_to_insert.append((cat_slug, subcat_name, display_name, classname, price))

    if not items_to_insert:
        return 0

    for slug, title, sort_order in CATEGORIES:
        await db.execute(
            """
            INSERT INTO shop_categories (slug, title, sort_order)
            VALUES (?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                title = excluded.title,
                sort_order = excluded.sort_order
            """,
            (slug, title, sort_order),
        )

    subcat_cache: dict[tuple[str, str], int] = {}
    for cat_slug, subcat_name, display_name, classname, price in items_to_insert:
        key = (cat_slug, subcat_name)
        if key not in subcat_cache:
            await db.execute(
                "INSERT OR IGNORE INTO shop_subcategories (category, name) VALUES (?, ?)",
                (cat_slug, subcat_name),
            )
            cur_sub = await db.execute(
                "SELECT id FROM shop_subcategories WHERE category = ? AND name = ?",
                (cat_slug, subcat_name),
            )
            sub_row = await cur_sub.fetchone()
            subcat_cache[key] = int(sub_row["id"])

        await db.execute(
            """
            INSERT INTO shop_items (category, subcategory_id, display_name, game_classname, price)
            VALUES (?, ?, ?, ?, ?)
            """,
            (cat_slug, subcat_cache[key], display_name, classname, price),
        )

    return len(items_to_insert)

if __name__ == "__main__":
    seed_shop()
