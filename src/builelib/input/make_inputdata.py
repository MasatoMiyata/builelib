import unicodedata
import xlrd
import json
import os
import copy
import re
import sys

from builelib import commons as bc
from builelib import database_loader
from builelib.input.air_conditioning_zones import validate_air_conditioning_zones
# Excelから作った中間JSONを、JSON直接入力と共通の処理で展開する。
from builelib.input.reference_specification import (
    REFERENCE_MARKER,
    REQUESTS_KEY,
)

# テンプレートファイルの保存場所
template_directory =  os.path.dirname(os.path.abspath(__file__)) + "/inputdata/"

# データベースファイルの保存場所
database_directory =  os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/database/"

# 検証結果メッセージ （global変数）
validation = {}

# -----------------------------------------------------------------------
# モジュールロード時に一度だけ DB を読み込み、input_options を生成する。
# 選択肢は database/*.json を「正」とする。
# -----------------------------------------------------------------------
db = database_loader.load_all_databases()
input_options = database_loader.get_input_options(db)

# 標準様式シートの短い言語非依存名と、従来の日本語名。
# 新しい入力シートでは F0 / F2-1 のような名前を優先し、既存ファイルとの
# 後方互換性のために従来名も引き続き受け付ける。
_FORM_SHEET_ALIASES = {
    "F0": ("F0", "0) 基本情報"),
    "F1": ("F1", "1) 室仕様"),
    "F2-1": ("F2-1", "2-1) 空調ゾーン"),
    "F2-2": ("F2-2", "2-2) 外壁構成", "2-2) 外壁構成 "),
    "F2-3": ("F2-3", "2-3) 窓仕様"),
    "F2-4": ("F2-4", "2-4) 外皮", "2-4) 外皮 "),
    "F2-5": ("F2-5", "2-5) 熱源"),
    "F2-6": ("F2-6", "2-6) 2次ﾎﾟﾝﾌﾟ"),
    "F2-7": ("F2-7", "2-7) 空調機"),
    "F3-1": ("F3-1", "3-1) 換気対象室", "3-1) 換気室"),
    "F3-2": ("F3-2", "3-2) 換気送風機"),
    "F3-3": ("F3-3", "3-3) 換気代替空調機", "3-3) 換気空調機"),
    "F4": ("F4", "4) 照明"),
    "F5-1": ("F5-1", "5-1) 給湯室"),
    "F5-2": ("F5-2", "5-2) 給湯機器"),
    "F6": ("F6", "6) 昇降機"),
    "F7-1": ("F7-1", "7-1) 太陽光発電"),
    "F7-3": ("F7-3", "7-3) コージェネレーション設備"),
}

_SP_SHEET_ALIASES = {
    "SP-CM": ("SP-CM", "SP-CM) 計算モード"),
    "SP-CD": ("SP-CD", "SP-CD) 気象"),
    "SP-REF": ("SP-REF", "SP-REF) 基準値"),
    "SP-RT-CP": ("SP-RT-CP", "SP-RT-CP) カレンダー"),
    "SP-RT-UC": ("SP-RT-UC", "SP-RT-UC) 室使用条件"),
    "SP-RT-SD": (
        "SP-RT-SD",
        "SP-RT-SD) 室スケジュール",
        "SP-RT-SD) スケジュール",
    ),
    "SP-AC-MD": ("SP-AC-MD", "SP-AC-MD) 空調モード"),
    "SP-AC-ST": ("SP-AC-ST", "SP-AC-ST) 日射熱取得率"),
    "SP-AC-RL": ("SP-AC-RL", "SP-AC-RL) 室負荷"),
    "SP-AC-OA": ("SP-AC-OA", "SP-AC-OA) 外気補正"),
    "SP-AC-AL": ("SP-AC-AL", "SP-AC-AL) 空調負荷"),
    "SP-AC-HS": ("SP-AC-HS", "SP-AC-HS) 熱源特性"),
    "SP-AC-WT": ("SP-AC-WT", "SP-AC-WT) 熱源送水温度"),
    "SP-AC-CW": ("SP-AC-CW", "SP-AC-CW) 熱源冷却水温度"),
    "SP-AC-FC": ("SP-AC-FC", "SP-AC-FC) 変流量・変風量制御"),
}

_SUPPORTED_SHEET_ALIASES = {**_FORM_SHEET_ALIASES, **_SP_SHEET_ALIASES}
_SHEET_ID_BY_ALIAS = {
    alias: sheet_id
    for sheet_id, aliases in _SUPPORTED_SHEET_ALIASES.items()
    for alias in aliases
}
_SHEET_HEADER_ID = re.compile(
    r"^(?:様式|Form)\s*(SP-[A-Z0-9]+(?:-[A-Z0-9]+)*|\d+(?:-\d+)?)(?=[.)\s:]|$)",
    re.IGNORECASE,
)
_SP_HEADER_ID = re.compile(r"^(SP-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?=[.)\s:]|$)", re.IGNORECASE)


def _sheet_id_from_header(value):
    """A1 の様式番号だけを読む。後続の名称や Rev 表記は判定に使わない。"""
    if not isinstance(value, str):
        return None
    header = unicodedata.normalize("NFKC", value).strip()
    if header in _SUPPORTED_SHEET_ALIASES:
        return header
    match = _SHEET_HEADER_ID.match(header)
    if match is None:
        sp_match = _SP_HEADER_ID.match(header)
        return sp_match.group(1).upper() if sp_match is not None else None
    sheet_id = match.group(1).upper()
    return sheet_id if sheet_id.startswith("SP-") else f"F{sheet_id}"


def _validate_sheet_names(wb):
    """対応様式の改名を検出する。非対応様式や補助シートは対象外。"""
    errors = []
    matched_aliases = {}
    for sheet_name in wb.sheet_names():
        sheet = wb.sheet_by_name(sheet_name)
        header = sheet.cell_value(0, 0) if sheet.nrows and sheet.ncols else None
        header_id = _sheet_id_from_header(header)
        alias_id = _SHEET_ID_BY_ALIAS.get(sheet_name)

        if alias_id is not None:
            matched_aliases.setdefault(alias_id, []).append(sheet_name)
        if alias_id is not None and header_id is not None and header_id != alias_id:
            errors.append(
                f"シート「{sheet_name}」のA1は様式{header_id}ですが、シート名は様式{alias_id}として認識されます。"
            )
        elif header_id in _SUPPORTED_SHEET_ALIASES and alias_id != header_id:
            allowed = "、".join(f"「{name}」" for name in _SUPPORTED_SHEET_ALIASES[header_id])
            errors.append(
                f"シート「{sheet_name}」のA1は様式{header_id}ですが、シート名を認識できません。"
                f"対応するシート名: {allowed}。"
            )

    for sheet_id, names in matched_aliases.items():
        if len(names) > 1:
            errors.append(f"様式{sheet_id}のシートが複数あります: {', '.join(names)}。")
    return errors


def _find_sheet_by_alias(wb, alias_table, sheet_id):
    """シートを言語非依存の短縮名または従来名から取得する。"""
    sheet_names = set(wb.sheet_names())
    for sheet_name in alias_table[sheet_id]:
        if sheet_name in sheet_names:
            return wb.sheet_by_name(sheet_name)
    return None


def _find_form_sheet(wb, form_name):
    """標準様式シートを取得する。"""
    return _find_sheet_by_alias(wb, _FORM_SHEET_ALIASES, form_name)


def _find_sp_sheet(wb, sheet_id):
    """SPシートを取得する。"""
    return _find_sheet_by_alias(wb, _SP_SHEET_ALIASES, sheet_id)

def get_input_options() -> dict:
    """入力値の選択肢一覧を返す関数（APIエンドポイント用）

    make_inputdata.py の input_options グローバル変数を返す。
    フロントエンドのドロップダウン生成に使用する。

    Returns:
        dict: 入力値の選択肢一覧（建物用途・室用途・熱源機種 等）
    """
    return input_options

# -----------------------------------------------------------------------
# i18n逆引きマップ（英語入力値 → 日本語DBキー）
# make_inputdata.py の read 時に英語値を正規化するために使用する。
# -----------------------------------------------------------------------
_i18n_en_raw = database_loader.load_translations("en")
_i18n_rev = {
    cat: {v: k for k, v in mapping.items()}
    for cat, mapping in _i18n_en_raw.items()
    if isinstance(mapping, dict) and cat != "roomType"
}

# 過去の入力値を現在の正規値へ読み替える。
_INPUT_VALUE_ALIASES = {
    "common_air_conditioning_hours": {
        "夜": "深夜",
    },
}

def _norm(value, category):
    """英語表示値を日本語DBキーに変換する（知らない値はそのまま通す）"""
    if not isinstance(value, str) or value == "":
        return value
    normalized = _i18n_rev.get(category, {}).get(value, value)
    return _INPUT_VALUE_ALIASES.get(category, {}).get(normalized, normalized)


def _norm_roomtype(rt_raw, bt_ja):
    """室用途の英語値を日本語DBキーに変換する（buildingType の日本語キーが必要）"""
    if not isinstance(rt_raw, str) or rt_raw == "":
        return rt_raw
    rt_rev = {v: k for k, v in _i18n_en_raw.get("roomType", {}).get(bt_ja, {}).items()}
    return rt_rev.get(rt_raw, rt_raw)


def _is_sheet_header(value, *labels):
    """セル内改行や連続空白を無視して、日本語・英語の見出しか判定する。"""
    if not isinstance(value, str):
        return False
    normalized = " ".join(value.split())
    return normalized in {" ".join(label.split()) for label in labels}


def _duplicate_definition(sources, key, source, label):
    """最初の定義位置を残し、同じ格納先への再定義を入力エラーにする。"""
    if key in sources:
        validation["error"].append(f"{source}: {label}が{sources[key]}の定義と重複しています。")
        return True
    sources[key] = source
    return False


def _named_columns(sheet, row, label, english_label):
    """名称を横に並べる特殊入力シートから、最初の定義の列だけを返す。"""
    columns = {}
    sources = {}
    field = label.replace("\n", "")
    for column, name in enumerate(sheet.row_values(row)):
        if name == "" or _is_sheet_header(name, label, field, english_label):
            continue
        source = f"{sheet.name} {xlrd.formula.colname(column)}{row + 1}"
        if not _duplicate_definition(sources, name, source, f"{field}「{name}」"):
            columns[name] = column
    return columns


# JSONキー名 → i18nカテゴリ のマッピング
_FIELD_TO_CATEGORY: dict[str, str] = {
    "buildingType":                      "buildingType",
    "airConditioningHours":               "common_air_conditioning_hours",
    "空調運転パターン":                   "common_air_conditioning_hours",
    "operationMode":                     "ac_operation_mode",
    "orientation":                       "common_orientation",
    "structureType":                     "common_structure_type",
    "wallType":                          "ac_wall_type",
    "wallInputMethod":                   "ac_wall_input_method",
    "windowInputMethod":                 "ac_window_input_method",
    "frameType":                         "ac_window_frame_type",
    "glassLayers":                       "ac_window_glass_layers",
    "blindType":                         "ac_window_blind",
    "ahuType":                           "ac_ahu_type",
    "fanType":                           "ac_ahu_fan_type",
    "heatExchanger":                     "ac_ahu_heat_exchanger",
    "heatExchangerControl":              "ac_ahu_heat_exchanger_control",
    "outdoorCooling":                    "ac_ahu_outdoor_cooling",
    "outdoorIntakeControl":              "ac_ahu_outdoor_intake_control",
    "simultaneousSupply":                "ac_operation_simultaneous_supply",
    "heatSourceNumberControl":           "ac_heat_source_number_control",
    "heatSourceOperationPriority":       "ac_heat_source_operation_priority",
    "heatStorageType":                   "ac_heat_storage_type",
    "pumpNumberControl":                 "ac_pump_number_control",
    "pumpOperationPriority":             "ac_pump_operation_priority",
    "pumpFlowControl":                   "ac_pump_flow_control",
    "ventilationMethod":                 "vt_ventilation_method",
    "vt_fanType":                        "vt_fan_type",
    "pacRoomUsage":                      "vt_pac_room_usage",
    "controlAirVolume":                  "vt_control_air_volume",
    "controlInverter":                   "vt_control_inverter",
    "controlHighEfficiencyMotor":        "vt_control_high_efficiency_motor",
    "OccupantSensingCTRL":               "lt_control_occupant_sensing",
    "IlluminanceSensingCTRL":            "lt_control_illuminance_sensing",
    "TimeScheduleCTRL":                  "lt_control_time_schedule",
    "InitialIlluminationCorrectionCTRL": "lt_control_iumination_correction",
    "fuelType":                          "hw_fuel_type",
    "heatSourceType":                    "hw_heat_source_type",
    "heatSourcePurpose":                 "hw_heat_source_purpose",
    "hotWaterUsage":                     "hw_hot_water_usage",
    "pipeInsulationLevel":               "hw_pipe_insulation_level",
    "waterSavingFixture":                "hw_water_saving_fixture",
    "controlType":                       "ev_control_type",
    "arrayType":                         "pv_array_type",
    "solarCellType":                     "pv_solar_cell_type",
    "24hoursOperation":                  "cgs_24hours_operation",
    "heatRecoveryPriority":              "cgs_heat_recovery_priority",
}


def normalize_input(input_dict: dict) -> None:
    """入力dictの英語表示値を日本語DBキーにインプレースで変換する。

    JSON API から受け取った入力データを計算エンジンが扱える形式に正規化する。
    日本語値はそのまま通過する。
    """
    # Rooms: buildingType / roomType の変換
    for room_data in input_dict.get("Rooms", {}).values():
        if not isinstance(room_data, dict):
            continue
        room_data["buildingType"] = _norm(room_data.get("buildingType", ""), "buildingType")
        bt_ja = room_data["buildingType"]
        room_data["roomType"] = _norm_roomtype(room_data.get("roomType", ""), bt_ja)

    # その他のセクション: _FIELD_TO_CATEGORY に基づいて再帰的に変換
    def _walk(obj: dict) -> None:
        for key, value in obj.items():
            if isinstance(value, dict):
                _walk(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        _walk(item)
            elif isinstance(value, str) and key in _FIELD_TO_CATEGORY:
                obj[key] = _norm(value, _FIELD_TO_CATEGORY[key])

    for section_key, section in input_dict.items():
        if section_key == "Rooms":
            continue
        if isinstance(section, dict):
            _walk(section)


# -----------------------------------------------------------------------
# 建物用途・室用途の読み替え辞書（database/*.json から読み込む）
# 建物用途: {"旧名称": "新名称"}
# 室用途:   {"建物用途": {"旧名称": "新名称"}}
# -----------------------------------------------------------------------
_BUILDING_TYPE_ALIASES: dict[str, str] = db["建物用途エイリアス"]
_ROOM_TYPE_ALIASES: dict[str, dict[str, str]] = db["室用途エイリアス"]
_FUEL_TYPE_ALIASES: dict[str, str] = db["燃料種別エイリアス"]
_FUEL_TO_HEATSOURCE: dict[str, str] = db["燃料種別から給湯熱源"]

def apply_type_alias(value: str, aliases: dict[str, str]) -> tuple[str, str | None]:
    """エイリアス辞書を適用する。

    Returns:
        (新値, 旧値) - 変換がなかった場合は旧値が None
    """
    new_value = aliases.get(value, value)
    return new_value, (value if new_value != value else None)


# -----------------------------------------------------------------------
# 建材名称の正規化
# NFKC正規化で全角→半角・全角スペース→半角スペースを一括変換した後、
# 辞書(_MATERIAL_NAME_ALIASES)で追加のエイリアスを適用する。
# -----------------------------------------------------------------------
_MATERIAL_NAME_ALIASES: dict[str, str] = {
    # 例: "旧名称": "新名称",
}

def normalize_material_name(name: str) -> str:
    """建材名称の表記ゆれを正規化する。

    1. 英語→日本語変換（i18nリバースルックアップ）
    2. NFKC正規化（全角英数→半角、全角スペース→半角スペース等）
    3. スペース除去（半角・全角スペースをすべて削除）
    4. 辞書(_MATERIAL_NAME_ALIASES)によるエイリアス変換
    """
    ja = _norm(name, "ac_heat_thermal_conductivity")
    normalized = unicodedata.normalize("NFKC", ja).replace(" ", "")

    return _MATERIAL_NAME_ALIASES.get(normalized, normalized)


# -----------------------------------------------------------------------
# 窓：建具の種類とガラスの層数の変換マップ
# -----------------------------------------------------------------------
def convert_window_frame_type(frame_type_webpro):
    """
    WEBPROの「建具の種類」からBuilelibの「建具の種類」に変換する関数
    """

    if frame_type_webpro == "木製(単板ガラス)":
        frame_type = "木製"
        layer_type = "単層"
    elif frame_type_webpro == "木製(複層ガラス)" or frame_type_webpro == "木製(二層複層ガラス)":
        frame_type = "木製"
        layer_type = "複層"
    elif frame_type_webpro == "木製(三層以上の複層ガラス)":
        frame_type = "木製"
        layer_type = "三層以上の複層"

    elif frame_type_webpro == "樹脂製(単板ガラス)":
        frame_type = "樹脂製"
        layer_type = "単層"
    elif frame_type_webpro == "樹脂製(複層ガラス)" or frame_type_webpro == "樹脂" or frame_type_webpro == "樹脂製(二層複層ガラス)":
        frame_type = "樹脂製"
        layer_type = "複層"
    elif frame_type_webpro == "樹脂製(三層以上の複層ガラス)":
        frame_type = "樹脂製"
        layer_type = "三層以上の複層"

    elif frame_type_webpro == "金属木複合製(単板ガラス)":
        frame_type = "金属木複合製"
        layer_type = "単層"
    elif frame_type_webpro == "金属木複合製(複層ガラス)" or frame_type_webpro == "金属木複合製(二層複層ガラス)":
        frame_type = "金属木複合製"
        layer_type = "複層"
    elif frame_type_webpro == "金属木複合製(三層以上の複層ガラス)":
        frame_type = "金属木複合製"
        layer_type = "三層以上の複層"

    elif frame_type_webpro == "金属樹脂複合製(単板ガラス)":
        frame_type = "金属樹脂複合製"
        layer_type = "単層"
    elif frame_type_webpro == "金属樹脂複合製(複層ガラス)" or frame_type_webpro == "アルミ樹脂複合" or frame_type_webpro == "金属樹脂複合製(二層複層ガラス)" :
        frame_type = "金属樹脂複合製"
        layer_type = "複層"
    elif frame_type_webpro == "金属樹脂複合製(三層以上の複層ガラス)" :
        frame_type = "金属樹脂複合製"
        layer_type = "三層以上の複層"

    elif frame_type_webpro == "金属製(単板ガラス)":
        frame_type = "金属製"
        layer_type = "単層"
    elif frame_type_webpro == "金属製(複層ガラス)" or frame_type_webpro == "アルミ" or frame_type_webpro == "金属製(二層以上の複層ガラス)":
        frame_type = "金属製"
        layer_type = "複層"

    else:
        frame_type = None
        layer_type = None

    return frame_type, layer_type


def check_duplicates(seq):
    """
    リストの要素の重複をチェックする関数
    """
    return len(seq) != len(set(seq))


def check_value(input_data, item_name, required=False, default=None, data_type=None, options=None, lower_limit=None, upper_limit=None):
    """
    データのチェックをし、値を返す関数 
        引数：入力値、入力値の名称、必須か否か、デフォルト値、型、選択肢、下限値、上限値
        不整合が生じた場合、グローバル変数 validation にメッセージを格納する。
    """

    # 必須項目のチェック
    if required and (input_data == "") and (default == None):
        
        validation["error"].append( item_name + "が入力されていません。必須項目です。")
    
    elif (required == False) and (input_data == "") and (default == None) and (data_type == "数値"):

        input_data = None

    elif (required == False) and (input_data == "") and (default == None) and (data_type == "文字列"):

        input_data = None

    elif (required == False) and (input_data == "") and (default == "") and (data_type == "文字列"):

        input_data = ""

    elif (required == False) and (input_data == "") and (default == "無") and (data_type == "文字列"):

        input_data = "無"

    elif (required == False) and (input_data == "") and (default == 0) and (data_type == "数値"):

        input_data = 0

    else:
        
        # 空欄チェック
        if (default != None) and (input_data == ""):
            input_data = default
            if type(default) is str:
                if input_data != "無":
                    validation["warning"].append( item_name + "が空欄であったため、デフォルト値 " + default +  " を使用しました。")
            else:
                validation["warning"].append( item_name + "が空欄であったため、デフォルト値 " + str(default) +  " を使用しました。")

        # 型チェック
        if data_type != None and (input_data != ""):
            if data_type == "文字列":
                input_data = str(input_data)
            elif data_type == "数値":
                try:
                    input_data = float(input_data)
                except:
                    input_data = None
                    validation["error"].append( item_name + "の入力が不正です。数値を入力してください。")
            elif data_type == "文字列か数値":
                if type(input_data) is not float:
                    input_data = str(input_data)
                else:
                    input_data = float(input_data)
            else:
                raise Exception('データ型の指定が不正です')

        # 選択肢チェック
        if options != None:
            if (input_data != "") and type(input_data) is str:
                if input_data not in options:
                    validation["error"].append( item_name + "の入力が不正です。選択肢から正しく選択（もしくは転記）してください。")

        # 閾値チェック（下限）
        if lower_limit != None:
            if (input_data != "") and type(input_data) is str:
                if len(input_data) < float(lower_limit):
                    validation["error"].append( item_name + "の文字数が下限(" + str(lower_limit) + "文字）を下回っています。")
            elif type(input_data) is float:
                if input_data < float(lower_limit):
                    validation["error"].append( item_name + "の値が下限(" + str(lower_limit) + "）を下回っています。")

        # 閾値チェック（上限）
        if upper_limit != None:
            if (input_data != "") and type(input_data) is str:
                if len(input_data) > float(upper_limit):
                    validation["error"].append( item_name + "の文字数が上限(" + str(upper_limit) + "文字）を超えています。")
            elif type(input_data) is float:
                if input_data > float(upper_limit):
                    validation["error"].append( item_name + "の値が上限(" + str(upper_limit) + "）を超えています。")

    return input_data


def set_default(value,default,datatype):
    """
    型をチェックし、デフォルト値を設定する関数
    → 期待された型と異なれば、"error"を返す。
    この関数は将来的には削除する。check_value に移行する。
    """
    if value == "":

        out = default

    else:

        if datatype == "str":
            try:
                out = str(value)
            except:
                out = "type error string"

        elif datatype == "float":
            try:
                out = float(value)
            except:
                out = "type error float"

        elif datatype == "int":
            try:
                out = int(value)
            except:
                out = "type error int"

        elif datatype == "float_or_str":
            try:
                out = float(value)
            except:
                out = str(value)

        else:
            out = value

    return out

# 計算対象設備があるかどうかを判定する関数
def set_isCalculatedEquipment(input):
    if input == "■":
        isEquip = True
    else:
        isEquip = False

    return isEquip


def make_jsondata_from_Ver2_sheet(inputfileName):
    """
    WEBPRO形式入力シートから 入力データ（辞書型）を生成するプログラム
    """

    global validation
    validation = {
        "error": [],
        "warning": []
    }

    # 入力シートの読み込み
    wb = xlrd.open_workbook(inputfileName)
    # 特殊入力で追加する室用途・流量制御方式を他の入力ファイルに持ち越さない。
    input_options = copy.deepcopy(get_input_options())

    # テンプレートjsonの読み込み
    with open( template_directory + 'template.json', 'r', encoding='utf-8') as f:
        data = json.load(f)

    validation["error"].extend(_validate_sheet_names(wb))
    if validation["error"]:
        return data, validation

    # 「基準設定仕様」の位置を記録するための変数（仕様値への展開は後で行う）。
    reference_requests = []
    zone_sources = {}
    envelope_source_rows = {}
    equipment_source_rows = {}
    
    #----------------------------------
    # 様式SP-CM：計算モード入力シート の読み込み
    #----------------------------------

    #  様式SP-CM 計算モード入力シート が存在しない場合は、全ての計算モードをTrueに設定
    data["CalculationMode"]["SP-CD 気象データ入力シート"] = True
    data["CalculationMode"]["SP-RT-UC 室使用条件入力シート"] = True
    data["CalculationMode"]["SP-RT-CP カレンダーパターン入力シート"] = True
    data["CalculationMode"]["SP-RT-SD 室スケジュール入力シート"] = True
    data["CalculationMode"]["SP-AC-MD 空調モード入力シート"] = True
    data["CalculationMode"]["SP-AC-ST 日射熱取得率（日別）入力シート"] = True
    data["CalculationMode"]["SP-AC-RL 室負荷（日別）入力シート"] = True
    data["CalculationMode"]["SP-AC-AL 空調負荷（時刻別）入力シート"] = True
    data["CalculationMode"]["SP-AC-OA: 外気エンタルピー補正値入力シート"] = True
    data["CalculationMode"]["SP-AC-HS 熱源機器特性入力シート"] = True
    data["CalculationMode"]["SP-AC-WT 熱源送水温度（日別）入力シート"] = True
    data["CalculationMode"]["SP-AC-CW 熱源冷却水温度（日別）入力シート"] = True
    data["CalculationMode"]["SP-AC-FC 変風量・変流量制御特性入力シート"] = True
    data["CalculationMode"]["SP-V-CL 換気制御効果率入力シート"] = True
    data["CalculationMode"]["SP-V-PR 換気代替空調機年間平均負荷率"] = True
    data["CalculationMode"]["SP-L-CL 照明制御効果率（時刻別）入力シート"] = True
    data["CalculationMode"]["SP-HW-WS 節湯器具入力シート"] = True
    data["CalculationMode"]["SP-HW-IM 配管保温仕様入力シート"] = True
    data["CalculationMode"]["SP-EV-CL 速度制御方式入力シート"] = True
    data["CalculationMode"]["SP-REF 基準値入力シート"] = True

    data["CalculationMode"]["空調と照明の連成計算"] = False
    data["CalculationMode"]["一次エネルギー換算係数"] = 9760
    
    sheet_SP_CM = _find_sp_sheet(wb, "SP-CM")
    if sheet_SP_CM is not None:

        mode_sources = {}
        for i in range(10,sheet_SP_CM.nrows):
            mode_id = sheet_SP_CM.cell_value(i, 0)
            if mode_id and _duplicate_definition(
                mode_sources, mode_id, f"{sheet_SP_CM.name} {i+1}行目", f"計算モード「{mode_id}」"
            ):
                continue

            if mode_id == "SP-CM-1":
                if sheet_SP_CM.cell_value(i, 2) != "" and isinstance(sheet_SP_CM.cell_value(i, 2), (int, float)):
                    data["CalculationMode"]["一次エネルギー換算係数"] = sheet_SP_CM.cell_value(i, 2)
                else:
                    data["CalculationMode"]["一次エネルギー換算係数"] = 9760

            elif mode_id == "SP-CM-2":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["空調と照明の連成計算"] = True
                else:
                    data["CalculationMode"]["空調と照明の連成計算"] = False
                
            elif mode_id == "SP-CD":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-CD 気象データ入力シート"] = True
                else:
                    data["CalculationMode"]["SP-CD 気象データ入力シート"] = False

            elif mode_id == "SP-RT-UC":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-RT-UC 室使用条件入力シート"] = True
                else:
                    data["CalculationMode"]["SP-RT-UC 室使用条件入力シート"] = False

            elif mode_id == "SP-RT-CP":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-RT-CP カレンダーパターン入力シート"] = True
                else:
                    data["CalculationMode"]["SP-RT-CP カレンダーパターン入力シート"] = False

            elif mode_id == "SP-RT-SD":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-RT-SD 室スケジュール入力シート"] = True
                else:
                    data["CalculationMode"]["SP-RT-SD 室スケジュール入力シート"] = False

            elif mode_id == "SP-AC-MD":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-AC-MD 空調モード入力シート"] = True
                else:
                    data["CalculationMode"]["SP-AC-MD 空調モード入力シート"] = False
                
            elif mode_id == "SP-AC-ST":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-AC-ST 日射熱取得率（日別）入力シート"] = True
                else:
                    data["CalculationMode"]["SP-AC-ST 日射熱取得率（日別）入力シート"] = False

            elif mode_id == "SP-AC-RL":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-AC-RL 室負荷（日別）入力シート"] = True
                else:
                    data["CalculationMode"]["SP-AC-RL 室負荷（日別）入力シート"] = False

            elif mode_id == "SP-AC-AL":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-AC-AL 空調負荷（時刻別）入力シート"] = True
                else:
                    data["CalculationMode"]["SP-AC-AL 空調負荷（時刻別）入力シート"] = False

            elif mode_id == "SP-AC-HS":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-AC-HS 熱源機器特性入力シート"] = True
                else:
                    data["CalculationMode"]["SP-AC-HS 熱源機器特性入力シート"] = False

            elif mode_id == "SP-AC-WT":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-AC-WT 熱源送水温度（日別）入力シート"] = True
                else:
                    data["CalculationMode"]["SP-AC-WT 熱源送水温度（日別）入力シート"] = False

            elif mode_id == "SP-AC-CW":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-AC-CW 熱源冷却水温度（日別）入力シート"] = True
                else:
                    data["CalculationMode"]["SP-AC-CW 熱源冷却水温度（日別）入力シート"] = False

            elif mode_id == "SP-AC-FC":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-AC-FC 変風量・変流量制御特性入力シート"] = True
                else:
                    data["CalculationMode"]["SP-AC-FC 変風量・変流量制御特性入力シート"] = False

            elif mode_id == "SP-V-CL":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-V-CL 換気制御効果率入力シート"] = True
                else:
                    data["CalculationMode"]["SP-V-CL 換気制御効果率入力シート"] = False

            elif mode_id == "SP-V-PR":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-V-PR 換気代替空調機年間平均負荷率"] = True
                else:
                    data["CalculationMode"]["SP-V-PR 換気代替空調機年間平均負荷率"] = False

            elif mode_id == "SP-L-CL":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-L-CL 照明制御効果率（時刻別）入力シート"] = True
                else:
                    data["CalculationMode"]["SP-L-CL 照明制御効果率（時刻別）入力シート"] = False

            elif mode_id == "SP-HW-WS":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-HW-WS 節湯器具入力シート"] = True
                else:
                    data["CalculationMode"]["SP-HW-WS 節湯器具入力シート"] = False

            elif mode_id == "SP-HW-IM":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-HW-IM 配管保温仕様入力シート"] = True
                else:
                    data["CalculationMode"]["SP-HW-IM 配管保温仕様入力シート"] = False

            elif mode_id == "SP-EV-CL":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-EV-CL 速度制御方式入力シート"] = True
                else:
                    data["CalculationMode"]["SP-EV-CL 速度制御方式入力シート"] = False

            elif mode_id == "SP-REF":
                if sheet_SP_CM.cell_value(i, 2) != "" and sheet_SP_CM.cell_value(i, 3) == "":
                    data["CalculationMode"]["SP-REF 基準値入力シート"] = True
                else:
                    data["CalculationMode"]["SP-REF 基準値入力シート"] = False

            else:
                validation["error"].append( "様式SP-CM.計算モード: 不正な行が存在します。")



    #----------------------------------
    # 様式SP-REF：基準値入力シート の読み込み
    #----------------------------------
    sheet_SP_REF = _find_sp_sheet(wb, "SP-REF")
    if data["CalculationMode"]["SP-REF 基準値入力シート"] and sheet_SP_REF is not None:

        try:

            data["SpecialInputData"]["reference_energy"] = {} 
            data["SpecialInputData"]["reference_energy"]["空調[MJ/年]"] = sheet_SP_REF.row_values(10)[2]
            data["SpecialInputData"]["reference_energy"]["換気[MJ/年]"] = sheet_SP_REF.row_values(11)[2]
            data["SpecialInputData"]["reference_energy"]["照明[MJ/年]"] = sheet_SP_REF.row_values(12)[2]
            data["SpecialInputData"]["reference_energy"]["給湯[MJ/年]"] = sheet_SP_REF.row_values(13)[2]
            data["SpecialInputData"]["reference_energy"]["昇降機[MJ/年]"] = sheet_SP_REF.row_values(14)[2]
            data["SpecialInputData"]["reference_energy"]["その他[MJ/年]"] = sheet_SP_REF.row_values(15)[2]

        except Exception as e:

            # 例外処理
            validation["error"].append( f"様式SP-REF 基準値: 入力データが不正です。{e}")


    #----------------------------------
    # 様式SP-CD：気象データ入力シート の読み込み
    #----------------------------------
    sheet_SP_CD = _find_sp_sheet(wb, "SP-CD")
    if data["CalculationMode"]["SP-CD 気象データ入力シート"] and sheet_SP_CD is not None:

        try:

            rows = [sheet_SP_CD.row_values(i) for i in range(10, sheet_SP_CD.nrows)]

            # 列ごとに抽出してfloat化
            cols = list(zip(*rows))

            # 365×24の行列に変更して保存
            data["SpecialInputData"]["climate_data"] = {
                "Tout": bc.trans_8760to36524([float(v) for v in cols[1]]),
                "Xout": bc.trans_8760to36524([float(v) for v in cols[2]]),
                "Iod": bc.trans_8760to36524([float(v) for v in cols[3]]),
                "Ios": bc.trans_8760to36524([float(v) for v in cols[4]]),
                "Inn": bc.trans_8760to36524([float(v) for v in cols[5]])
            }

            # 緯度・経度の入力がある場合
            if sheet_SP_CD.ncols > 8 and sheet_SP_CD.row_values(2)[9] == "CD-10":
                data["SpecialInputData"]["climate_data"]["latitude"] = sheet_SP_CD.row_values(10)[6]
                data["SpecialInputData"]["climate_data"]["longitude"] = sheet_SP_CD.row_values(10)[7]
                data["SpecialInputData"]["climate_data"]["longitude_std"] = sheet_SP_CD.row_values(10)[8]
            else:
                validation["warning"].append("様式SP-CD.気象データ: 緯度・経度の列が存在しません。")
                        
        except Exception as e:

            # 例外処理
            validation["error"].append( f"様式SP-CD.気象データ: 入力データが不正です。{e}")

    #----------------------------------
    # 様式SP-RT-CP：カレンダー入力シート の読み込み
    #----------------------------------
    sheet_SP_RT_CP = _find_sp_sheet(wb, "SP-RT-CP")
    if data["CalculationMode"]["SP-RT-CP カレンダーパターン入力シート"] and sheet_SP_RT_CP is not None:

        try:

            data["SpecialInputData"]["calender"] = {}

            calender_column_num = _named_columns(
                sheet_SP_RT_CP, 4, "カレンダー\nパターン名称", "Calendar Pattern Name"
            )

            # データの読み込み
            for pattern_name in calender_column_num:
                dataSP_RT_CP_tmp = []
                for i in range(10,365+10):
                    dataSP_RT_CP_tmp.append( int(sheet_SP_RT_CP.cell_value(i, calender_column_num[pattern_name])) ) 
                data["SpecialInputData"]["calender"][pattern_name] = dataSP_RT_CP_tmp


        except Exception as e:

            # 例外処理
            validation["error"].append( f"様式SP-RT-CP カレンダーパターン: 入力データが不正です。{e}")

    #----------------------------------
    # 様式SP-RT-SD：室スケジュール入力シート の読み込み
    #----------------------------------
    sheet_SP_RT_SD = _find_sp_sheet(wb, "SP-RT-SD")
    if data["CalculationMode"]["SP-RT-SD 室スケジュール入力シート"] and sheet_SP_RT_SD is not None:

        try:

            data["SpecialInputData"]["room_schedule"] = {}
            schedule_sources = {}

            for i in range(10,sheet_SP_RT_SD.nrows):

                # シートから「行」の読み込み
                data_SP_RT_SD = sheet_SP_RT_SD.row_values(i)

                if data_SP_RT_SD[0] != "":
                    name = data_SP_RT_SD[0]
                    if _duplicate_definition(
                        schedule_sources, name, f"{sheet_SP_RT_SD.name} {i+1}行目", f"室スケジュール名称「{name}」"
                    ):
                        continue
                    data["SpecialInputData"]["room_schedule"][name] = [float(x) for x in data_SP_RT_SD[1:25]]
            
        except Exception as e:

            # 例外処理
            validation["error"].append( f"様式SP-RT-SD 室スケジュール: 入力データが不正です。{e}" )

    #----------------------------------
    # 様式SP-RT-UC：室使用条件入力シート の読み込み
    #----------------------------------
    sheet_SP_RT_UC = _find_sp_sheet(wb, "SP-RT-UC")
    if data["CalculationMode"]["SP-RT-UC 室使用条件入力シート"] and sheet_SP_RT_UC is not None:

        try:

            data["SpecialInputData"]["room_usage_condition"] = {}
            usage_sources = {}

            # デフォルトデータベースの読み込み
            with open(database_directory + "common_room_usage_schedule.json", 'r', encoding='utf-8') as f:
                RoomUsageSchedule = json.load(f)

            for i in range(10,sheet_SP_RT_UC.nrows):

                # シートから「行」の読み込み
                data_SP_RT_UC = sheet_SP_RT_UC.row_values(i)
                data_SP_RT_UC.extend( [""]*(29-len(data_SP_RT_UC)) )   # 空白文字を入れる（最大28列）

                building_type  = _norm(data_SP_RT_UC[0], "buildingType")  # 建物用途
                # 既存室用途の英語名なら日本語DBキーへ揃え、任意名称ならそのまま保持する。
                room_type_name = _norm_roomtype(data_SP_RT_UC[1], building_type)  # 新しい室用途名称
                base_room_type = _norm_roomtype(data_SP_RT_UC[2], building_type)  # ベースとする室用途名称

                # 次の条件を満たせば入力されていれば処理を実行
                if building_type != "" and room_type_name != "":

                    # 建物用途
                    if building_type not in RoomUsageSchedule:
                        print(building_type)
                        raise Exception ("建物用途が不正です")
                    elif building_type not in data["SpecialInputData"]["room_usage_condition"]:
                        data["SpecialInputData"]["room_usage_condition"][building_type] = {}

                    # 標準値の変更は許可し、同一シート内の正規化後の組み合わせだけを照合する。
                    if _duplicate_definition(
                        usage_sources, (building_type, room_type_name), f"{sheet_SP_RT_UC.name} {i+1}行目",
                        f"建物用途「{building_type}」と室用途「{room_type_name}」の組み合わせ",
                    ):
                        continue

                    # 様式のバリデーション用にデータベースを更新
                    input_options["室用途"][building_type].append(room_type_name)

                    # ベースとする室用途の条件をコピー
                    if base_room_type != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name] = copy.deepcopy(RoomUsageSchedule[building_type][base_room_type])
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["id"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間空調時間"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["標準換気風量"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["基準設定換気方式"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["基準設定全圧損失"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["設定照度"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["基準設定照明消費電力"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間給湯日数"]
                        del data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["newHASP"]
                    else:
                        raise Exception ("ベースとする室用途が入力されていません")
                    
                    # ベースとする室用途の保存（負荷計算の係数、基準値の呼び出しについてはこの室用途を使用する）
                    data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["ベースとする室用途"] = base_room_type

                    if data_SP_RT_UC[3] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["空調運転パターン"] = _norm(
                            data_SP_RT_UC[3], "common_air_conditioning_hours"
                        )

                    if data_SP_RT_UC[4] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["カレンダーパターン"] = data_SP_RT_UC[4]

                    # パターン1
                    if data_SP_RT_UC[5] != "":
                        if data_SP_RT_UC[5] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["室同時使用率"]["パターン1"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[5]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[6] != "":
                        if data_SP_RT_UC[6] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["照明発熱密度比率"]["パターン1"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[6]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[7] != "":
                        if data_SP_RT_UC[7] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["人体発熱密度比率"]["パターン1"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[7]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[8] != "":
                        if data_SP_RT_UC[8] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["機器発熱密度比率"]["パターン1"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[8]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    # パターン2
                    if data_SP_RT_UC[9] != "":
                        if data_SP_RT_UC[9] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["室同時使用率"]["パターン2"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[9]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[10] != "":
                        if data_SP_RT_UC[10] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["照明発熱密度比率"]["パターン2"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[10]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[11] != "":
                        if data_SP_RT_UC[11] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["人体発熱密度比率"]["パターン2"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[11]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[12] != "":
                        if data_SP_RT_UC[12] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["機器発熱密度比率"]["パターン2"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[12]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    # パターン3
                    if data_SP_RT_UC[13] != "":
                        if data_SP_RT_UC[13] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["室同時使用率"]["パターン3"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[13]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[14] != "":
                        if data_SP_RT_UC[14] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["照明発熱密度比率"]["パターン3"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[14]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[15] != "":
                        if data_SP_RT_UC[15] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["人体発熱密度比率"]["パターン3"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[15]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[16] != "":
                        if data_SP_RT_UC[16] in data["SpecialInputData"]["room_schedule"]:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["スケジュール"]["機器発熱密度比率"]["パターン3"] = data["SpecialInputData"]["room_schedule"][data_SP_RT_UC[16]]
                        else:
                            raise Exception ("スケジュールが規定されていません")

                    if data_SP_RT_UC[17] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["照明発熱参照値"] = float(data_SP_RT_UC[17])
                    if data_SP_RT_UC[18] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["人体発熱参照値"] = float(data_SP_RT_UC[18])
                    if data_SP_RT_UC[19] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["機器発熱参照値"] = float(data_SP_RT_UC[19])
                    if data_SP_RT_UC[20] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["作業強度指数"] = int(data_SP_RT_UC[20])
                    if data_SP_RT_UC[21] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["外気導入量"] = float(data_SP_RT_UC[21])
                    if data_SP_RT_UC[22] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間換気時間"] = float(data_SP_RT_UC[22])
                    if data_SP_RT_UC[23] != "":
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間照明点灯時間"] = float(data_SP_RT_UC[23])


                    if not (data_SP_RT_UC[24] == "" and data_SP_RT_UC[25] == "" and data_SP_RT_UC[26] == "" and data_SP_RT_UC[27] == ""):
                        
                        data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量の単位"] = "[L/m2日]"

                        if data_SP_RT_UC[24] != "":
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量（洗面）"] = float(data_SP_RT_UC[24])
                        else:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量（洗面）"] = 0
                        if data_SP_RT_UC[25] != "":
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量（シャワー）"] = float(data_SP_RT_UC[25])
                        else:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量（シャワー）"] = 0
                        if data_SP_RT_UC[26] != "":
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量（厨房）"] = float(data_SP_RT_UC[26])
                        else:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量（厨房）"] = 0
                        if data_SP_RT_UC[27] != "":
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量（その他）"] = float(data_SP_RT_UC[27])
                        else:
                            data["SpecialInputData"]["room_usage_condition"][building_type][room_type_name]["年間湯使用量（その他）"] = 0

        except Exception as e:

            # 例外処理
            validation["error"].append( f"様式SP-RT-UC 室使用条件: 入力データが不正です。{e}" )

    #----------------------------------
    # 様式SP-AC-MD：空調運転モード入力シート の読み込み
    #----------------------------------
    sheet_SP_AC_MD = _find_sp_sheet(wb, "SP-AC-MD")
    if data["CalculationMode"]["SP-AC-MD 空調モード入力シート"] and sheet_SP_AC_MD is not None:

        try:

            data["SpecialInputData"]["AC_operation_mode"] = {
                "operation_mode": [],
                "setpoint_temperature": [],
                "setpoint_humidity": [],
            }

            for i in range(10,365+10):

                data_SP_AC_MD = sheet_SP_AC_MD.row_values(i)

                operation_mode = data_SP_AC_MD[1]
                if isinstance(operation_mode, str):
                    operation_mode = operation_mode.removesuffix("期")

                data["SpecialInputData"]["AC_operation_mode"]["operation_mode"].append(
                    _norm(operation_mode, "ac_operation_mode")
                )
                data["SpecialInputData"]["AC_operation_mode"]["setpoint_temperature"].append( data_SP_AC_MD[2] )
                data["SpecialInputData"]["AC_operation_mode"]["setpoint_humidity"].append( data_SP_AC_MD[3] )

        except Exception as e:

            # 例外処理
            validation["error"].append( f"様式SP-AC-MD. 空調モード: 入力データが不正です。{e}")

    #----------------------------------
    # 様式SP-2 熱源特性入力シート の読み込み
    #----------------------------------
    sheet_SP2 = _find_sp_sheet(wb, "SP-AC-HS")
    if data["CalculationMode"]["SP-AC-HS 熱源機器特性入力シート"] and sheet_SP2 is not None:

        data["SpecialInputData"]["heatsource_performance"] = {}

        ref_name = ""
        operation_mode = ""
        curve_type = ""
        curve_sources = {}
        property_sources = {}
        skip_curve = False

        # 行のループ（nrowsが10より小さいと空行列になる）
        for i in range(10,sheet_SP2.nrows):

            # シートから「行」の読み込み
            dataSP2 = sheet_SP2.row_values(i)
            if not any(value != "" for value in dataSP2):
                continue
            dataSP2.extend([""] * (15 - len(dataSP2)))
            source = f"{sheet_SP2.name} {i+1}行目"

            # 「熱源機種名称」が空白でなければ。
            if (dataSP2[0] != ""):

                # 既存機種の英語名なら日本語DBキーへ揃え、任意名称ならそのまま保持する。
                ref_name = _norm(dataSP2[0], "ac_heat_source_performance")  # 熱源機種名の更新

                # データがなければ作成
                if ref_name not in data["SpecialInputData"]["heatsource_performance"]:

                    data["SpecialInputData"]["heatsource_performance"][ref_name] = {
                        "ID": "任意評定",
                        "冷房時の特性": {
                            "燃料種類": "",
                            "熱源種類": "",
                            "能力比": [],
                            "入力比": [],
                            "部分負荷特性": [],
                            "送水温度特性": []
                        },
                        "暖房時の特性": {
                            "燃料種類": "",
                            "熱源種類": "",
                            "能力比": [],
                            "入力比": [],
                            "部分負荷特性": [],
                            "送水温度特性": []
                        }
                    }

            # 「冷房／暖房」が空白でなければ。
            if (dataSP2[1] != ""):

                input_operation_mode = _norm(dataSP2[1], "ac_operation_mode")

                if input_operation_mode == "冷房":
                    operation_mode = "冷房時の特性"
                elif input_operation_mode == "暖房":
                    operation_mode = "暖房時の特性"
                else:
                    raise Exception("予期せぬ選択肢です。")

            # 「特性の種類」が空白でなければ。
            if (dataSP2[4] != ""):

                curve_type = _norm(dataSP2[4], "ac_heat_source_curve_type")
                skip_curve = _duplicate_definition(
                    curve_sources, (ref_name, operation_mode, curve_type), source,
                    f"熱源機種「{ref_name}」の{operation_mode}「{curve_type}」",
                )

            # E列が空の行は直前の曲線の区間。重複した曲線の続きも読み飛ばす。
            if skip_curve:
                continue
            mode_data = data["SpecialInputData"]["heatsource_performance"][ref_name][operation_mode]
            if dataSP2[1] != "":
                # 同一機種・運転モードの別曲線では共通情報を再掲できるが、異なる値で上書きしない。
                for field, value in (
                    ("燃料種類", _norm(dataSP2[2], "ac_heat_source_fuel_type")),
                    ("熱源種類", _norm(dataSP2[3], "ac_heat_source_type")),
                ):
                    if value == "" or value == mode_data[field]:
                        continue
                    if not _duplicate_definition(
                        property_sources, (ref_name, operation_mode, field), source,
                        f"熱源機種「{ref_name}」の{operation_mode}の{field}",
                    ):
                        mode_data[field] = value

            mode_data.setdefault(curve_type, []).append({
                "下限": set_default(dataSP2[5], 0, "float"),
                "上限": set_default(dataSP2[6], 0, "float"),
                "冷却水温度下限": set_default(dataSP2[7], None, "float"),
                "冷却水温度上限": set_default(dataSP2[8], None, "float"),
                "係数": {
                    "a4": set_default(dataSP2[9], 0, "float"),
                    "a3": set_default(dataSP2[10], 0, "float"),
                    "a2": set_default(dataSP2[11], 0, "float"),
                    "a1": set_default(dataSP2[12], 0, "float"),
                    "a0": set_default(dataSP2[13], 0, "float")
                },
                "基整促係数": set_default(dataSP2[14], 1.0, "float")
            })

    #----------------------------------
    # 様式SP-AC-FC 変風量・変流量制御特性入力シート の読み込み
    #----------------------------------
    sheet_SP1 = _find_sp_sheet(wb, "SP-AC-FC")
    if data["CalculationMode"]["SP-AC-FC 変風量・変流量制御特性入力シート"] and sheet_SP1 is not None:

        data["SpecialInputData"]["flow_control"] = {}
        control_sources = {}

        # 行のループ（nrowsが10より小さいと空行列になる）
        for i in range(10,sheet_SP1.nrows):

            # シートから「行」の読み込み
            dataSP1 = sheet_SP1.row_values(i)

            if dataSP1[0] != "":

                if _duplicate_definition(
                    control_sources, dataSP1[0], f"{sheet_SP1.name} {i+1}行目", f"制御方式名称「{dataSP1[0]}」"
                ):
                    continue

                data["SpecialInputData"]["flow_control"][dataSP1[0]] = {
                    "Type": "任意評定",
                    "a4": float(dataSP1[1]),
                    "a3": float(dataSP1[2]),
                    "a2": float(dataSP1[3]),
                    "a1": float(dataSP1[4]),
                    "a0": float(dataSP1[5])
                }
                # Excelファイル変換中のバリデーション（check_value）で使用する選択肢に追加する。
                # JSON変換後のバリデーション（inputdata_validation）は commons.py が
                # SpecialInputData["flow_control"] を読んでスキーマに動的注入するため、ここでは不要。
                input_options["流量制御方式"].append(dataSP1[0])

    #----------------------------------
    # 様式0 基本情報入力シート の読み込み
    #----------------------------------
    sheet_BL = _find_form_sheet(wb, "F0")
    if sheet_BL is not None:

        try:

            # シート名称
            sheet_BL_name = sheet_BL.row_values(0)[0]

            # WEBPRO Ver.3.9以降対応（8行目に「評価対象」が追加されている）
            if sheet_BL_name[-5:] == "Rev.2":

                # BL-1	建築物の名称
                data["Building"]["Name"] = \
                    check_value(sheet_BL.cell(9, 2).value, "様式0.基本情報 10行目:「③建築物の名称」", True, None, "文字列", None, 0, 100)

                # BL-2	都道府県 (選択)
                data["Building"]["BuildingAddress"]["Prefecture"] = \
                    check_value(str(sheet_BL.cell(10, 3).value), "様式0.基本情報 11行目:「④都道府県」", False, None, "文字列", None, 0, 100)
                
                # BL-3	建築物所在地 市区町村 (選択)
                if sheet_BL.ncols <= 5:
                    data["Building"]["BuildingAddress"]["City"] = None
                else:
                    data["Building"]["BuildingAddress"]["City"] = \
                        check_value(str(sheet_BL.cell(10, 5).value), "様式0.基本情報 11行目:「④市区町村」", False, None, "文字列", None, 0, 100)
                
                # BL-4	丁目、番地等
                data["Building"]["BuildingAddress"]["Address"] = \
                    check_value(str(sheet_BL.cell(11, 2).value), "様式0.基本情報 12行目:「④所在地（詳細）」", False, None, "文字列", None, 0, 100)
                
                # BL-5	地域の区分	(自動)
                area_num = sheet_BL.cell(12, 2).value
                if type(area_num) is str and (area_num.endswith("地域")):  # 
                    area_num = area_num.replace("地域","")
                elif type(area_num) is not str:
                    area_num = str(int(area_num))

                data["Building"]["Region"] = \
                    check_value(area_num, "様式0.基本情報 13行目:「⑤地域の区分」", True, None, "文字列", input_options["地域区分"], None, None)

                # BL-6	年間日射地域区分 (自動)
                data["Building"]["AnnualSolarRegion"] = \
                    check_value(str(sheet_BL.cell(18, 2).value), "様式0.基本情報 19行目:「⑪年間日射地域区分」", True, "A3", "文字列", input_options["年間日射地域区分"], None, None)
                
                # BL-7	延べ面積  [㎡]	(数値)
                data["Building"]["BuildingFloorArea"] = \
                    check_value(str(sheet_BL.cell(17, 2).value), "様式0.基本情報 18行目:「⑩延べ面積」", True, None, "数値", None, 0, None)

                # BL-8	「他人から供給された熱（冷熱）」の一次エネルギー換算係数 (数値)
                data["Building"]["Coefficient_DHC"]["Cooling"] = \
                    check_value(str(sheet_BL.cell(19, 2).value), "様式0.基本情報 20行目:「⑫他人から供給された熱（冷熱）の一次エネ換算係数」", None, 1.36, "数値", None, 0, None)
                            
                # BL-9	「他人から供給された熱（温熱）」の一次エネルギー換算係数 (数値)
                data["Building"]["Coefficient_DHC"]["Heating"] = \
                    check_value(str(sheet_BL.cell(20, 2).value), "様式0.基本情報 21行目:「⑬他人から供給された熱（温熱）の一次エネ換算係数」", None, 1.36, "数値", None, 0, None)

            else:

                # BL-1	建築物の名称
                data["Building"]["Name"] = \
                    check_value(sheet_BL.cell(8, 2).value, "様式0.基本情報 9行目:「③建築物の名称」", True, None, "文字列", None, 0, 100)

                # BL-2	都道府県 (選択)
                data["Building"]["BuildingAddress"]["Prefecture"] = \
                    check_value(str(sheet_BL.cell(9, 3).value), "様式0.基本情報 10行目:「④都道府県」", False, None, "文字列", None, 0, 100)
                
                # BL-3	建築物所在地 市区町村 (選択)
                if sheet_BL.ncols <= 5:
                    data["Building"]["BuildingAddress"]["City"] = None
                else:
                    data["Building"]["BuildingAddress"]["City"] = \
                        check_value(str(sheet_BL.cell(9, 5).value), "様式0.基本情報 10行目:「④市区町村」", False, None, "文字列", None, 0, 100)
                
                # BL-4	丁目、番地等
                data["Building"]["BuildingAddress"]["Address"] = \
                    check_value(str(sheet_BL.cell(10, 2).value), "様式0.基本情報 11行目:「④所在地（詳細）」", False, None, "文字列", None, 0, 100)
                
                # BL-5	地域の区分	(自動)
                area_num = sheet_BL.cell(11, 2).value
                if type(area_num) is str and (area_num.endswith("地域")):  # 
                    area_num = area_num.replace("地域","")
                elif type(area_num) is not str:
                    area_num = str(int(area_num))

                data["Building"]["Region"] = \
                    check_value(area_num, "様式0.基本情報 12行目:「⑤地域の区分」", True, None, "文字列", input_options["地域区分"], None, None)

                # BL-6	年間日射地域区分 (自動)
                data["Building"]["AnnualSolarRegion"] = \
                    check_value(str(sheet_BL.cell(17, 2).value), "様式0.基本情報 18行目:「⑪年間日射地域区分」", True, "A3", "文字列", input_options["年間日射地域区分"], None, None)
                
                # BL-7	延べ面積  [㎡]	(数値)
                data["Building"]["BuildingFloorArea"] = \
                    check_value(str(sheet_BL.cell(16, 2).value), "様式0.基本情報 17行目:「⑩延べ面積」", True, None, "数値", None, 0, None)

                # BL-8	「他人から供給された熱（冷熱）」の一次エネルギー換算係数 (数値)
                data["Building"]["Coefficient_DHC"]["Cooling"] = \
                    check_value(str(sheet_BL.cell(18, 2).value), "様式0.基本情報 19行目:「⑫他人から供給された熱（冷熱）の一次エネ換算係数」", None, 1.36, "数値", None, 0, None)
                            
                # BL-9	「他人から供給された熱（温熱）」の一次エネルギー換算係数 (数値)
                data["Building"]["Coefficient_DHC"]["Heating"] = \
                    check_value(str(sheet_BL.cell(19, 2).value), "様式0.基本情報 20行目:「⑬他人から供給された熱（温熱）の一次エネ換算係数」", None, 1.36, "数値", None, 0, None)

        except:

            validation["error"].append("様式0.基本情報: 読み込み時に予期せぬエラーが発生しました。")

    #----------------------------------
    # 様式1 室仕様入力シート の読み込み
    # （ Builelibでは、各設備のシートに記載された建物用途・室用途は使わず、様式1の情報を使う ）
    #----------------------------------
    sheet_BL = _find_form_sheet(wb, "F1")
    if sheet_BL is not None:

        # 初期化
        roomKey = None

        # シート名称
        sheet_BL_name = sheet_BL.row_values(0)[0]

        # 行のループ
        for i in range(10,sheet_BL.nrows):

            # シートから「行」の読み込み
            dataBL = sheet_BL.row_values(i)

            # 階と室名が空欄でない場合
            if (dataBL[0] != "") and (dataBL[1] != ""):

                # 数値で入力された室名を文字列に変換
                if sheet_BL.cell_type(i,1) == xlrd.XL_CELL_NUMBER:
                    dataBL[1] = str(int(sheet_BL.cell_value(i,1)))

                # 階＋室をkeyとする
                roomKey = str(dataBL[0]) + '_' + str(dataBL[1])

                if roomKey in data["Rooms"]:

                    validation["error"].append( "様式1.室仕様:「①階・室名」の組み合わせに重複があります（"+ str(i+1) +"行目「"+ roomKey +"」）。")

                else:

                    # 主たる建物用途（英語値も受け付ける）
                    mainbuildingType = _norm(str(dataBL[2]), "buildingType")

                    if sheet_BL_name[-5:] == "Rev.2":  # 2024年4月以降のシート（室用途が2列に分離）

                        buildingType = _norm(str(dataBL[3]), "buildingType")
                        roomType = _norm_roomtype(str(dataBL[4]), buildingType)

                    else:

                        # 建物用途
                        buildingType = _norm(str(dataBL[2]), "buildingType")
                        roomType = _norm_roomtype(str(dataBL[3]), buildingType)                            

                        # 2022.10更新のWebプログラムに対応（建物用途-室用途）
                        if "-" in roomType:
                            buildingType = roomType.split("-")[0]
                            roomType = roomType.split("-")[1]

                    # 建物用途の読み替え
                    buildingType, old = apply_type_alias(buildingType, _BUILDING_TYPE_ALIASES)
                    if old:
                        validation["warning"].append(f"様式1.室仕様 {i+1}行目: 建物用途「{old}」を「{buildingType}」に置き換えました。")

                    # 室用途の読み替え（建物用途ごとのエイリアスを参照）
                    roomType, old = apply_type_alias(roomType, _ROOM_TYPE_ALIASES.get(buildingType, {}))
                    if old:
                        validation["warning"].append(f"様式1.室仕様 {i+1}行目: 室用途「{old}」を「{roomType}」に置き換えました。")


                    # 建物用途のチェック
                    buildingType = check_value(buildingType, "様式1.室仕様 "+ str(i+1) +"行目:「②建物用途」", True, None, "文字列", input_options["建物用途"], None, None)
                    
                    # 室用途のチェック
                    if buildingType in  input_options["室用途"]:
                        roomType = check_value(roomType, "様式1.室仕様 "+ str(i+1) +"行目:「②室用途」", True, None, "文字列", input_options["室用途"][buildingType], None, None)
                    else:
                        validation["warning"].append( "様式1.室仕様 "+ str(i+1) +"行目:「②室用途」の整合性チェックができませんでした。")


                    if sheet_BL_name[-5:] == "Rev.2":  # 2024年4月以降のシート（室用途が2列に分離）

                        # ゾーンはないと想定。
                        data["Rooms"][roomKey] = {
                                "mainbuildingType": mainbuildingType,
                                "buildingType": buildingType,  
                                "roomType": roomType,
                                "floorHeight": 
                                    check_value(dataBL[5+1], "様式1.室仕様 "+ str(i+1) +"行目:「④階高」", False, None, "数値", None, 0, None),
                                "ceilingHeight":
                                    check_value(dataBL[6+1], "様式1.室仕様 "+ str(i+1) +"行目:「⑤天井高」", False, None, "数値", None, 0, None),
                                "roomArea":
                                    check_value(dataBL[4+1], "様式1.室仕様 "+ str(i+1) +"行目:「③室面積」", True, None, "数値", None, 0, None),
                                "zone": None,
                                "modelBuildingType":
                                    check_value(dataBL[11+1], "様式1.室仕様 "+ str(i+1) +"行目:「⑦モデル建物」", False, None, "文字列", None, None, None),
                                "buildingGroup": None,
                                "Info": 
                                    check_value(dataBL[12+1], "様式1.室仕様 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                        }

                    else:

                        # ゾーンはないと想定。
                        data["Rooms"][roomKey] = {
                                "mainbuildingType": mainbuildingType,
                                "buildingType": buildingType,  
                                "roomType": roomType,
                                "floorHeight": 
                                    check_value(dataBL[5], "様式1.室仕様 "+ str(i+1) +"行目:「④階高」", False, None, "数値", None, 0, None),
                                "ceilingHeight":
                                    check_value(dataBL[6], "様式1.室仕様 "+ str(i+1) +"行目:「⑤天井高」", False, None, "数値", None, 0, None),
                                "roomArea":
                                    check_value(dataBL[4], "様式1.室仕様 "+ str(i+1) +"行目:「③室面積」", True, None, "数値", None, 0, None),
                                "zone": None,
                                "modelBuildingType":
                                    check_value(dataBL[11], "様式1.室仕様 "+ str(i+1) +"行目:「⑦モデル建物」", False, None, "文字列", None, None, None),
                                "buildingGroup": None,
                                "Info": 
                                    check_value(dataBL[12], "様式1.室仕様 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                        }

    #----------------------------------
    # 様式2-1 空調ゾーン入力シート の読み込み
    #----------------------------------
    sheet_AC1 = _find_form_sheet(wb, "F2-1")
    if sheet_AC1 is not None:
        roomKey = None  # ②のゾーンキー。①の室キーとは独立して扱う。
        zone_members = {}
        for i in range(10, sheet_AC1.nrows):
            dataAC1 = sheet_AC1.row_values(i)
            source = f"{sheet_AC1.name} {i+1}行目"
            for column in (1, 8):
                if sheet_AC1.cell_type(i, column) == xlrd.XL_CELL_NUMBER:
                    dataAC1[column] = str(int(sheet_AC1.cell_value(i, column)))
            if all(dataAC1[column] == "" for column in (0, 1, 7, 8, 9, 10)):
                roomKey = None
                continue
            if dataAC1[0] == "" or dataAC1[1] == "":
                validation["error"].append(f"{source}: AirConditioningZone -> ?:「①階・室名」を入力してください。")
                roomKey = None
                continue
            member_key = f"{dataAC1[0]}_{dataAC1[1]}"
            if dataAC1[7] != "" or dataAC1[8] != "":
                if dataAC1[7] == "" or dataAC1[8] == "":
                    validation["error"].append(f"{source}: AirConditioningZone -> ?:「②階・空調ゾーン名」を両方入力してください。")
                    roomKey = None
                    continue
                roomKey = f"{dataAC1[7]}_{dataAC1[8]}"
            elif roomKey is None:
                validation["error"].append(f"{source}: AirConditioningZone -> ?: 引継ぎ元の空調ゾーンがありません。「②階・空調ゾーン名」を入力してください。")
                continue

            if roomKey not in data["AirConditioningZone"]:
                AHU_insideLoad = check_value(dataAC1[9], f"{source}:「③空調機群名称（室負荷）」", True, None, "文字列")
                AHU_outdoorLoad = check_value(dataAC1[10], f"{source}:「④空調機群名称（外気負荷）」", True, None, "文字列")


                # 冷暖同時供給については、暫定で「無」を入れておく。後に再度判定。
                data["AirConditioningZone"][roomKey] = {
                    "isNatualVentilation": "無",
                    "isSimultaneousSupply": "無",
                    "AHU_cooling_insideLoad": AHU_insideLoad,
                    "AHU_cooling_outdoorLoad": AHU_outdoorLoad,
                    "AHU_heating_insideLoad": AHU_insideLoad,
                    "AHU_heating_outdoorLoad": AHU_outdoorLoad,
                    "Info": check_value(dataAC1[11], f"{source}:「⑤備考」", False, None, "文字列"),
                }
                zone_members[roomKey] = []

                # 「基準設定仕様」の展開時に必要となる情報を記録：
                if AHU_insideLoad == REFERENCE_MARKER or AHU_outdoorLoad == REFERENCE_MARKER:
                    reference_requests.append({
                        "equipment": "空調機群", "zone": roomKey,
                        "source": f"{source}（空調機群名称）",
                    })
            else:
                for column, field in ((9, "AHU_cooling_insideLoad"), (10, "AHU_cooling_outdoorLoad")):
                    if dataAC1[column] != "" and str(dataAC1[column]) != data["AirConditioningZone"][roomKey][field]:
                        validation["error"].append(f"{source}: AirConditioningZone -> {roomKey}: 空調機群名称が他の所属室と一致しません。")
            zone_members[roomKey].append(member_key)
            zone_sources[roomKey] = " / ".join(filter(None, (zone_sources.get(roomKey), source)))

        for zone_name, members in zone_members.items():
            # 従来の同名1室1ゾーンでは生成JSONの形を変えない。
            if members != [zone_name]:
                data["AirConditioningZone"][zone_name]["roomKeys"] = members

    #----------------------------------
    # 様式2-2 外壁構成入力シート の読み込み
    #----------------------------------
    sheet_BE2 = _find_form_sheet(wb, "F2-2")
    if sheet_BE2 is not None:

        # 初期化
        eltKey = None
        inputMethod = None

        # シート名称
        sheet_BE2_name = sheet_BE2.row_values(0)[0]

        # 行のループ
        for i in range(10,sheet_BE2.nrows):

            # シートから「行」の読み込み
            dataBE2 = sheet_BE2.row_values(i)

            # 外壁名称が空欄でない場合
            if (dataBE2[0] != ""):

                # 外壁名称をkeyとする（上書き）
                eltKey = check_value(dataBE2[0], "様式2-2.外壁構成 "+ str(i+1) +"行目:「①外壁名称」", True, None, "文字列", None, 0, None)

                if eltKey in data["WallConfigure"]:

                    validation["error"].append( "様式2-2.外壁構成:「①外壁名称」に重複があります（"+ str(i+1) +"行目「"+ eltKey +"」）。")

                else:
                
                    # 外壁の種類
                    walltype = check_value(_norm(dataBE2[1], "ac_wall_type"), "様式2-2.外壁構成 "+ str(i+1) +"行目:「②壁の種類」", True, None, "文字列", input_options["外壁の種類"], None, None)

                    # 日射吸収率(2024年4月 日射吸収率が入力可能に)
                    if sheet_BE2_name[-5:] == "Rev.2":
                        solarAbsorptionRatio = check_value(dataBE2[7], "様式2-2.外壁構成 "+ str(i+1) +"行目:「⑧日射吸収率」", False, None, "数値", None, 0, None)
                    else:
                        solarAbsorptionRatio = None

                    # 入力方法を識別
                    if dataBE2[2] != "":
                        inputMethod = "熱貫流率を入力"
                    else:
                        inputMethod = "建材構成を入力"
                    
                    if inputMethod == "熱貫流率を入力":

                        if sheet_BE2_name[-5:] == "Rev.2": 

                            data["WallConfigure"][eltKey] = {
                                    "wall_type_webpro": walltype,
                                    "structureType": "その他",
                                    "solarAbsorptionRatio": solarAbsorptionRatio,
                                    "inputMethod": inputMethod,
                                    "Uvalue":
                                        check_value(dataBE2[2], "様式2-2.外壁構成 "+ str(i+1) +"行目:「③熱貫流率」", True, None, "数値", None, 0, None),
                                    "Info":
                                        check_value(dataBE2[8], "様式2-2.外壁構成 "+ str(i+1) +"行目:「⑨備考」", False, None, "文字列", None, None, None),
                                }
                        
                        else:

                            data["WallConfigure"][eltKey] = {
                                    "wall_type_webpro": walltype,
                                    "structureType": "その他",
                                    "solarAbsorptionRatio": solarAbsorptionRatio,
                                    "inputMethod": inputMethod,
                                    "Uvalue":
                                        check_value(dataBE2[2], "様式2-2.外壁構成 "+ str(i+1) +"行目:「③熱貫流率」", True, None, "数値", None, 0, None),
                                    "Info":
                                        check_value(dataBE2[6], "様式2-2.外壁構成 "+ str(i+1) +"行目:「⑦備考」", False, None, "文字列", None, None, None),
                                }

                    elif inputMethod == "建材構成を入力":

                        # 次の行を読み込み
                        dataBE2 = sheet_BE2.row_values(i+1)

                        if sheet_BE2_name[-5:] == "Rev.2": 

                            if (dataBE2[4] != "") or (dataBE2[5] != ""):

                                material_name = normalize_material_name(dataBE2[4])

                                data["WallConfigure"][eltKey] = {
                                        "wall_type_webpro": walltype,
                                        "structureType": "その他",
                                        "solarAbsorptionRatio": solarAbsorptionRatio,
                                        "inputMethod": inputMethod,
                                        "layers": [
                                            {
                                            "materialID":
                                                check_value(material_name, "様式2-2.外壁構成 "+ str(i+2) +"行目:「⑤建材名称 ("+material_name+")」", False, None, "文字列", input_options["建材の種類"], None, None),
                                            "conductivity":
                                                check_value(dataBE2[5], "様式2-2.外壁構成 "+ str(i+2) +"行目:「⑥熱伝導率」", False, None, "数値", None, 0, None),
                                            "thickness":
                                                check_value(dataBE2[6], "様式2-2.外壁構成 "+ str(i+2) +"行目:「⑦厚み」", False, None, "数値", None, 0, None),
                                            "Info":
                                                check_value(dataBE2[8], "様式2-2.外壁構成 "+ str(i+2) +"行目:「⑨備考」", False, None, "文字列", None, None, None),
                                            }
                                        ]
                                    }

                            else:
                                
                                # 1行目が空白の場合
                                data["WallConfigure"][eltKey] = {
                                        "wall_type_webpro": walltype,
                                        "structureType": "その他",
                                        "solarAbsorptionRatio": solarAbsorptionRatio,
                                        "inputMethod": inputMethod,
                                        "layers": [
                                        ]
                                    }

                            for loop in range(2,10):

                                # 次の行を読み込み
                                dataBE2 = sheet_BE2.row_values(i+loop)
                                
                                if (dataBE2[4] != "") or (dataBE2[5] != ""):

                                    material_name = normalize_material_name(dataBE2[4])

                                    data["WallConfigure"][eltKey]["layers"].append(
                                        {
                                            "materialID":
                                                check_value(material_name, "様式2-2.外壁構成 "+ str(i+loop+1) +"行目:「⑤建材名称 ("+material_name+")」", False, None, "文字列", input_options["建材の種類"], None, None),
                                            "conductivity":
                                                check_value(dataBE2[5], "様式2-2.外壁構成 "+ str(i+loop+1) +"行目:「⑥熱伝導率」", False, None, "数値", None, 0, None),
                                            "thickness":
                                                check_value(dataBE2[6], "様式2-2.外壁構成 "+ str(i+loop+1) +"行目:「⑦厚み」", False, None, "数値", None, 0, None),
                                            "Info":
                                                check_value(dataBE2[8], "様式2-2.外壁構成 "+ str(i+loop+1) +"行目:「⑨備考」", False, None, "文字列", None, None, None),
                                        }
                                    )


                        else:

                            if dataBE2[4] != "":

                                material_name = normalize_material_name(dataBE2[4])

                                data["WallConfigure"][eltKey] = {
                                        "wall_type_webpro": walltype,
                                        "structureType": "その他",
                                        "solarAbsorptionRatio": solarAbsorptionRatio,
                                        "inputMethod": inputMethod,
                                        "layers": [
                                            {
                                            "materialID": 
                                                check_value(material_name, "様式2-2.外壁構成 "+ str(i+2) +"行目:「⑤建材名称 ("+material_name+")」", False, None, "文字列", input_options["建材の種類"], None, None),
                                            "conductivity": None,
                                            "thickness":
                                                check_value(dataBE2[5], "様式2-2.外壁構成 "+ str(i+2) +"行目:「⑥厚み」", False, None, "数値", None, 0, None),
                                            "Info":
                                                check_value(dataBE2[6], "様式2-2.外壁構成 "+ str(i+2) +"行目:「⑦備考」", False, None, "文字列", None, None, None),
                                            }
                                        ]
                                    }

                            else:
                                
                                # 1行目が空白の場合
                                data["WallConfigure"][eltKey] = {
                                        "wall_type_webpro": walltype,
                                        "structureType": "その他",
                                        "solarAbsorptionRatio": solarAbsorptionRatio,
                                        "inputMethod": inputMethod,
                                        "layers": [
                                        ]
                                    }

                            for loop in range(2,10):

                                # 次の行を読み込み
                                dataBE2 = sheet_BE2.row_values(i+loop)
                                
                                if dataBE2[4] != "":

                                    material_name = normalize_material_name(dataBE2[4])

                                    data["WallConfigure"][eltKey]["layers"].append(
                                        {
                                            "materialID": 
                                                check_value(material_name, "様式2-2.外壁構成 "+ str(i+loop+1) +"行目:「⑤建材名称 ("+material_name+")」", False, None, "文字列", input_options["建材の種類"], None, None),
                                            "conductivity": None,
                                            "thickness":
                                                check_value(dataBE2[5], "様式2-2.外壁構成 "+ str(i+loop+1) +"行目:「⑥厚み」", False, None, "数値", None, 0, None),
                                            "Info":
                                                check_value(dataBE2[6], "様式2-2.外壁構成 "+ str(i+loop) +"行目:「⑦備考」", False, None, "文字列", None, None, None),
                                        }
                                    )

    #----------------------------------
    # 様式2-3 窓仕様入力シート の読み込み
    #----------------------------------
    sheet_BE3 = _find_form_sheet(wb, "F2-3")
    if sheet_BE3 is not None:

        # 初期化
        eltKey = None
        inputMethod = None

        # 行のループ
        for i in range(10,sheet_BE3.nrows):

            # シートから「行」の読み込み
            dataBE3 = sheet_BE3.row_values(i)

            # 開口部仕様名称が空欄でない場合
            if (dataBE3[0] != ""):

                # 開口部仕様名称をkeyとする（上書き）
                eltKey = check_value(dataBE3[0], "様式2-3.窓仕様 "+ str(i+1) +"行目:「①開口部名称」", True, None, "文字列", None, 0, None)

                if eltKey in data["WindowConfigure"]:

                    validation["error"].append( "様式2-3.窓仕様:「①開口部名称」に重複があります（"+ str(i+1) +"行目「"+ eltKey +"」）。")

                else:

                    # 入力方法を識別
                    if (dataBE3[1] != "") and (dataBE3[2] != ""):
                        inputMethod = "性能値を入力"
                    elif (dataBE3[5] != "") and (dataBE3[6] != ""):
                        inputMethod = "ガラスの性能を入力"
                    elif (dataBE3[4] != ""):
                        inputMethod = "ガラスの種類を入力"
                    else:
                        validation["error"].append( "様式2-3.窓仕様 "+ str(i+1) +"行目: 入力が不正です。")

                    if inputMethod == "性能値を入力":

                        data["WindowConfigure"][eltKey] = {
                                "windowArea": 1,
                                "windowWidth": None,
                                "windowHeight": None,
                                "inputMethod": inputMethod,
                                "windowUvalue": 
                                    check_value(dataBE3[1], "様式2-3.窓仕様 "+ str(i+1) +"行目:「②窓の熱貫流率」", True, None, "数値", None, 0, None),
                                "windowIvalue":
                                    check_value(dataBE3[2], "様式2-3.窓仕様 "+ str(i+1) +"行目:「③窓の日射熱取得率」", True, None, "数値", None, 0, None),
                                "layerType": "単層",
                                "glassUvalue":
                                    check_value(dataBE3[5], "様式2-3.窓仕様 "+ str(i+1) +"行目:「⑥ガラスの熱貫流率」", False, None, "数値", None, 0, None),
                                "glassIvalue":
                                    check_value(dataBE3[6], "様式2-3.窓仕様 "+ str(i+1) +"行目:「⑦ガラスの日射熱取得率」", False, None, "数値", None, 0, None),
                                "Info":
                                    check_value(dataBE3[7], "様式2-3.窓仕様 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                            }

                    elif inputMethod == "ガラスの性能を入力":

                        frame_type_webpro = check_value(_norm(dataBE3[3], "ac_window_frame_type"), "様式2-3.窓仕様 "+ str(i+1) +"行目:「④建具の種類」", True, None, "文字列", input_options["建具の種類"], None, None)
                        frameType, layer_type = convert_window_frame_type(frame_type_webpro)

                        data["WindowConfigure"][eltKey] = {
                                "windowArea": 1,
                                "windowWidth": None,
                                "windowHeight": None,
                                "inputMethod": inputMethod,
                                "frameType": frameType,
                                "layerType": layer_type,
                                "glassUvalue":
                                    check_value(dataBE3[5], "様式2-3.窓仕様 "+ str(i+1) +"行目:「⑥ガラスの熱貫流率」", True, None, "数値", None, 0, None),
                                "glassIvalue":
                                    check_value(dataBE3[6], "様式2-3.窓仕様 "+ str(i+1) +"行目:「⑦ガラスの日射熱取得率」", True, None, "数値", None, 0, None),
                                "Info":
                                    check_value(dataBE3[7], "様式2-3.窓仕様 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                            }

                    elif inputMethod == "ガラスの種類を入力":

                        frame_type_webpro = check_value(_norm(dataBE3[3], "ac_window_frame_type"), "様式2-3.窓仕様 "+ str(i+1) +"行目:「④建具の種類」", True, None, "文字列", input_options["建具の種類"], None, None)
                        frame_type, layer_type = convert_window_frame_type(frame_type_webpro)
                            
                        data["WindowConfigure"][eltKey] = {
                                "windowArea": 1,
                                "windowWidth": None,
                                "windowHeight": None,
                                "inputMethod": inputMethod,
                                "frameType": frame_type,
                                "layerType": layer_type,
                                "glassID":
                                    check_value(dataBE3[4], "様式2-3.窓仕様 "+ str(i+1) +"行目:「⑤ガラスの種類」", True, None, "文字列", input_options["ガラスの種類"], None, None),
                                "Info":
                                    check_value(dataBE3[7], "様式2-3.窓仕様 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                            }

                    else:
                        validation["error"].append( "様式2-3.窓仕様 "+ str(i+1) +"行目: 入力が不正です。")

    #----------------------------------
    # 様式2-4 外皮入力シート の読み込み
    # （ Builelibでは、窓面積 を窓の枚数と読み替える。 ）
    #----------------------------------
    sheet_BE1 = _find_form_sheet(wb, "F2-4")
    if sheet_BE1 is not None:

        def envelope_name(value, label, options, required):
            """基準設定仕様だけは、通常の名称一覧にないため展開まで検証を保留する。"""
            if value == REFERENCE_MARKER:
                return value
            return check_value(value, label, required, None if required else "無", "文字列", options, None, None)

        # 初期化
        roomKey = None

        # 庇の番号
        evaes_num = 0

        # 行のループ
        for i in range(10,sheet_BE1.nrows):

            # シートから「行」の読み込み
            dataBE1 = sheet_BE1.row_values(i)

            # 数値で入力された室名を文字列に変換
            if sheet_BE1.cell_type(i,1) == xlrd.XL_CELL_NUMBER:
                dataBE1[1] = str(int(sheet_BE1.cell_value(i,1)))
                
            # 階と室名が空欄でない場合
            if (dataBE1[0] != "") and (dataBE1[1] != ""):

                # 階＋室＋ゾーン名をkeyとする（上書き）
                roomKey = str(dataBE1[0]) + '_' + str(dataBE1[1])

                if roomKey in data["EnvelopeSet"]:

                    validation["error"].append( "様式2-4.外皮:「①空調ゾーン名称」に重複があります（"+ str(i+1) +"行目「"+ roomKey +"」）。")
                
                elif roomKey not in data["AirConditioningZone"]:

                    validation["error"].append( "様式2-4.外皮:「①空調ゾーン名称」が 様式2-1.空調ゾーン入力シートで定義されてません。（"+ str(i+1) +"行目「"+ roomKey +"」）。")

                else:

                    # 外壁の種類の判定（Ver.2のみ）
                    dataBE1[2] = _norm(str(dataBE1[2]), "common_orientation")
                    if str(dataBE1[2]) == "日陰":
                        dataBE1[2] = "北"
                        wallType = "日の当たらない外壁"
                        validation["warning"].append( "様式2-4.外皮 "+ str(i+1) +"行目: 方位「日陰」を「北（日の当たらない外壁）」に置き換えました。")
                    elif str(dataBE1[2]) == "水平":
                        dataBE1[2] = "水平（下）"
                        wallType = "日の当たる外壁"
                        validation["warning"].append( "様式2-4.外皮 "+ str(i+1) +"行目: 方位「水平」を「水平（下）」に置き換えました。")
                    else:
                        wallType = "日の当たる外壁"

                    # 日よけ効果係数
                    if dataBE1[3] != "" and dataBE1[4] != "":
                        EavesID = "庇" + str(int(evaes_num))
                        evaes_num += 1

                        data["ShadingConfigure"][EavesID] = {
                            "shadingEffect_C":
                                check_value(dataBE1[3], "様式2-4.外皮 "+ str(i+1) +"行目:「③日よけ効果係数（冷房）」", False, None, "数値", None, 0, 1),
                            "shadingEffect_H":
                                check_value(dataBE1[4], "様式2-4.外皮 "+ str(i+1) +"行目:「③日よけ効果係数（暖房）」", False, None, "数値", None, 0, 1),
                            "x1": None,
                            "x2": None,
                            "x3": None,
                            "y1": None,
                            "y2": None,
                            "y3": None,
                            "zxPlus":  None,
                            "zxMinus": None,
                            "zyPlus":  None,
                            "zyMinus": None,
                            "Info": None
                        }
                    else:
                        EavesID = "無"

                    data["EnvelopeSet"][roomKey] = {
                            "isAirconditioned": "有",
                            "WallList": [
                                {
                                    "Direction":
                                        check_value(_norm(dataBE1[2], "common_orientation"), "様式2-4.外皮 "+ str(i+1) +"行目:「②方位」", True, None, "文字列", input_options["方位"], None, None),
                                    "EnvelopeArea":
                                        check_value(dataBE1[6], "様式2-4.外皮 "+ str(i+1) +"行目:「⑤外皮面積（窓含）」", True, None, "数値", None, 0, None),
                                    "EnvelopeWidth": None,
                                    "EnvelopeHeight": None,
                                    "WallSpec":
                                        envelope_name(dataBE1[5], "様式2-4.外皮 "+ str(i+1) +"行目:「④外壁名称」", data["WallConfigure"], True),
                                    "WallType": wallType,
                                    # 接地壁判定で WallType が後から上書きされても、
                                    # 入力時の「日陰」を表示用途で識別できるよう保持する。
                                    "OriginalWallType": wallType,
                                    "WindowList":[
                                        {
                                            "WindowID":
                                                envelope_name(dataBE1[7], "様式2-4.外皮 "+ str(i+1) +"行目:「⑥開口部名称」", data["WindowConfigure"], False),
                                            "WindowNumber":
                                                check_value(dataBE1[8], "様式2-4.外皮 "+ str(i+1) +"行目:「⑦窓面積」", False, None, "数値", None, 0, None),
                                            "isBlind":
                                                check_value(_norm(dataBE1[9], "ac_window_blind"), "様式2-4.外皮 "+ str(i+1) +"行目:「⑧ブラインドの有無」", False, "無", "文字列", input_options["ブラインドの有無"], None, None),
                                            "EavesID": EavesID,
                                            "Info":
                                                check_value(dataBE1[10], "様式2-4.外皮 "+ str(i+1) +"行目:「⑨備考」", False, None, "文字列", None, None, None),
                                        }
                                    ]       
                                }
                            ],
                        }
                    # 後段で生成要求を作るときに、配列位置から元のExcel行を引けるようにする。
                    envelope_source_rows[(roomKey, 0, None)] = i + 1
                    envelope_source_rows[(roomKey, 0, 0)] = i + 1

            else: # 階と室名が空欄である場合

                if (dataBE1[2] == "") and (roomKey in data["EnvelopeSet"]):  # 方位が空白である場合 →　日よけ効果係数と窓のみ読み込む

                    if (dataBE1[5] != ""): # もし方位が空白で外壁名称に入力があったらエラー 
                        dataBE1[5] = "無"
                        validation["error"].append( "様式2-4.外皮 "+ str(i+1) +"行目: 「④外壁名称」が入力されている行は「②方位」の入力が必須です。")

                    # 日よけ効果係数
                    if dataBE1[3] != "" and dataBE1[4] != "":
                        EavesID = "庇" + str(int(evaes_num))
                        evaes_num += 1

                        data["ShadingConfigure"][EavesID] = {
                            "shadingEffect_C":
                                check_value(dataBE1[3], "様式2-4.外皮 "+ str(i+1) +"行目:「③日よけ効果係数（冷房）」", False, None, "数値", None, 0, 1),
                            "shadingEffect_H":
                                check_value(dataBE1[4], "様式2-4.外皮 "+ str(i+1) +"行目:「③日よけ効果係数（暖房）」", False, None, "数値", None, 0, 1),
                            "x1": None,
                            "x2": None,
                            "x3": None,
                            "y1": None,
                            "y2": None,
                            "y3": None,
                            "zxPlus":  None,
                            "zxMinus": None,
                            "zyPlus":  None,
                            "zyMinus": None,
                            "Info": None
                        }
                    else:
                        EavesID = "無"
                    
                    if (dataBE1[7] != ""):
                        
                        data["EnvelopeSet"][roomKey]["WallList"][-1]["WindowList"].append(
                            {
                                "WindowID":
                                    envelope_name(dataBE1[7], "様式2-4.外皮 "+ str(i+1) +"行目:「⑥開口部名称」", data["WindowConfigure"], False),
                                "WindowNumber":
                                    check_value(dataBE1[8], "様式2-4.外皮 "+ str(i+1) +"行目:「⑦窓面積」", False, None, "数値", None, 0, None),
                                "isBlind":
                                    check_value(_norm(dataBE1[9], "ac_window_blind"), "様式2-4.外皮 "+ str(i+1) +"行目:「⑧ブラインドの有無」", False, "無", "文字列", input_options["ブラインドの有無"], None, None),
                                "EavesID": EavesID,
                                "Info":
                                    check_value(dataBE1[10], "様式2-4.外皮 "+ str(i+1) +"行目:「⑨備考」", False, None, "文字列", None, None, None),
                            }
                        )
                        wall_index = len(data["EnvelopeSet"][roomKey]["WallList"]) - 1
                        window_index = len(data["EnvelopeSet"][roomKey]["WallList"][-1]["WindowList"]) - 1
                        envelope_source_rows[(roomKey, wall_index, window_index)] = i + 1

                elif roomKey in data["EnvelopeSet"]: # 方位が空白ではない場合。

                    # 外壁の種類の判定（Ver.2のみ）
                    dataBE1[2] = _norm(str(dataBE1[2]), "common_orientation")
                    if str(dataBE1[2]) == "日陰":
                        dataBE1[2] = "北"
                        wallType = "日の当たらない外壁"
                        validation["warning"].append( "様式2-4.外皮 "+ str(i+1) +"行目: 方位「日陰」を「北（日の当たらない外壁）」に置き換えました。")
                    elif str(dataBE1[2]) == "水平":
                        dataBE1[2] = "水平（下）"
                        wallType = "日の当たる外壁"
                        validation["warning"].append( "様式2-4.外皮 "+ str(i+1) +"行目: 方位「水平」を「水平（下）」に置き換えました。")
                    else:
                        wallType = "日の当たる外壁"

                    # 日よけ効果係数
                    if dataBE1[3] != "" and dataBE1[4] != "":
                        EavesID = "庇" + str(int(evaes_num))
                        evaes_num += 1

                        data["ShadingConfigure"][EavesID] = {
                            "shadingEffect_C":
                                check_value(dataBE1[3], "様式2-4.外皮 "+ str(i+1) +"行目:「③日よけ効果係数（冷房）」", False, None, "数値", None, 0, 1),
                            "shadingEffect_H":
                                check_value(dataBE1[4], "様式2-4.外皮 "+ str(i+1) +"行目:「③日よけ効果係数（暖房）」", False, None, "数値", None, 0, 1),
                            "x1": None,
                            "x2": None,
                            "x3": None,
                            "y1": None,
                            "y2": None,
                            "y3": None,
                            "zxPlus":  None,
                            "zxMinus": None,
                            "zyPlus":  None,
                            "zyMinus": None,
                            "Info": None
                        }
                    else:
                        EavesID = "無"

                    data["EnvelopeSet"][roomKey]["WallList"].append(
                        {
                            "Direction":
                                check_value(_norm(dataBE1[2], "common_orientation"), "様式2-4.外皮 "+ str(i+1) +"行目:「②方位」", True, None, "文字列", input_options["方位"], None, None),
                            "EnvelopeArea":
                                check_value(dataBE1[6], "様式2-4.外皮 "+ str(i+1) +"行目:「⑤外皮面積（窓含）」", True, None, "数値", None, 0, None),
                            "EnvelopeWidth": None,
                            "EnvelopeHeight": None,
                            "WallSpec":
                                envelope_name(dataBE1[5], "様式2-4.外皮 "+ str(i+1) +"行目:「④外壁名称」", data["WallConfigure"], True),
                            "WallType": wallType,
                            # 接地壁判定で WallType が後から上書きされても、
                            # 入力時の「日陰」を表示用途で識別できるよう保持する。
                            "OriginalWallType": wallType,
                            "WindowList":[
                                {
                                    "WindowID":
                                        envelope_name(dataBE1[7], "様式2-4.外皮 "+ str(i+1) +"行目:「⑥開口部名称」", data["WindowConfigure"], False),
                                    "WindowNumber":
                                        check_value(dataBE1[8], "様式2-4.外皮 "+ str(i+1) +"行目:「⑦窓面積」", False, None, "数値", None, 0, None),
                                    "isBlind":
                                        check_value(_norm(dataBE1[9], "ac_window_blind"), "様式2-4.外皮 "+ str(i+1) +"行目:「⑧ブラインドの有無」", False, "無", "文字列", input_options["ブラインドの有無"], None, None),
                                    "EavesID": EavesID,
                                    "Info":
                                        check_value(dataBE1[10], "様式2-4.外皮 "+ str(i+1) +"行目:「⑨備考」", False, None, "文字列", None, None, None),
                                }
                            ]       
                        }
                    )
                    wall_index = len(data["EnvelopeSet"][roomKey]["WallList"]) - 1
                    envelope_source_rows[(roomKey, wall_index, None)] = i + 1
                    envelope_source_rows[(roomKey, wall_index, 0)] = i + 1

    # 「基準設定仕様」の展開時に必要となる情報を記録：
    # 仕様値に展開する際にエラーが生じたときのために、様式2-4で指定された外壁・窓の「Excel上の位置」も記録する。
    for zone_name, envelope in data["EnvelopeSet"].items():
        for wall_index, wall in enumerate(envelope["WallList"]):
            if wall["WallSpec"] == REFERENCE_MARKER:
                reference_requests.append({
                    "equipment": "外壁", "zone": zone_name, "wallIndex": wall_index,
                    "source": f"{sheet_BE1.name if sheet_BE1 is not None else '様式2-4.外皮'} "
                              f"{envelope_source_rows.get((zone_name, wall_index, None), '?')}行目（外壁名称）",
                })
            for window_index, window in enumerate(wall["WindowList"]):
                if window["WindowID"] == REFERENCE_MARKER:
                    reference_requests.append({
                        "equipment": "窓", "zone": zone_name, "wallIndex": wall_index,
                        "windowIndex": window_index,
                        "source": f"{sheet_BE1.name if sheet_BE1 is not None else '様式2-4.外皮'} "
                                  f"{envelope_source_rows.get((zone_name, wall_index, window_index), '?')}行目（開口部名称）",
                    })

    # Excelでは様式2-4の「⑦窓面積」をWindowNumberに保存し、窓仕様のwindowAreaは1とする。
    # 基準設定仕様の窓も同じ扱いなので、仕様値へ展開する前に面積を比較できる。
    for zone_name, envelope in data["EnvelopeSet"].items():
        for wall in envelope["WallList"]:
            window_area_total = 0
            for window in wall["WindowList"]:
                window_id = window["WindowID"]
                if window_id == "無" or (window_id != REFERENCE_MARKER and window_id not in data["WindowConfigure"]):
                    continue
                area = window["WindowNumber"]
                if isinstance(area, (int, float)):
                    window_area_total += area
            envelope_area = wall["EnvelopeArea"]
            if isinstance(envelope_area, (int, float)) and envelope_area < window_area_total:
                validation["error"].append(
                    f"様式2-4.外皮仕様: 空調ゾーン「{zone_name}」の窓面積が外皮面積よりも大きくなっています。"
                )

    ## 接地壁の扱い（様式2-2 → 様式2-4）
    for eltKey in data["WallConfigure"]:
        if data["WallConfigure"][eltKey]["wall_type_webpro"] == "接地壁":
            for room_name in data["EnvelopeSet"]:
                for wall_id, wall_conf in enumerate(data["EnvelopeSet"][room_name]["WallList"]):
                    if wall_conf["WallSpec"] == eltKey:
                        data["EnvelopeSet"][room_name]["WallList"][wall_id]["WallType"] = "地盤に接する外壁"

    #----------------------------------
    # 様式2-5 熱源入力シート の読み込み
    #----------------------------------
    sheet_AC2 = _find_form_sheet(wb, "F2-5")
    if sheet_AC2 is not None:
        
        ## 熱源機器特性
        with open(database_directory + "ac_heat_source_performance.json", 'r', encoding='utf-8') as f:
            HeatSourcePerformance = json.load(f)

        # SP-2で作成した機種を追加
        if "SpecialInputData" in data:
            if "heatsource_performance" in data["SpecialInputData"]:
                HeatSourcePerformance.update(data["SpecialInputData"]["heatsource_performance"])

        # 初期化
        unitKey = None
        modeKey_C = None
        modeKey_H = None

        # 行のループ
        for i in range(10,sheet_AC2.nrows):

            # シートから「行」の読み込み
            dataAC2 = sheet_AC2.row_values(i)

            # 熱源群名称と運転モードが空欄でない場合
            if (dataAC2[0] != ""):      
                
                unitKey = check_value(dataAC2[0], "様式2-5.熱源 "+ str(i+1) +"行目:「①熱源群名称」", True, None, "文字列", None, None, None)
                
                if unitKey in data["HeatsourceSystem"]:

                    validation["error"].append( "様式2-5.熱源:「①熱源群名称」に重複があります（"+ str(i+1) +"行目「"+ unitKey +"」）。")

                else:

                    # 冷暖同時供給の有無
                    isSimultaneous_flag = check_value(_norm(dataAC2[1],"ac_operation_simultaneous_supply"), "様式2-5.熱源 "+ str(i+1) +"行目:「②冷暖同時供給の有無」", False, "無", "文字列", input_options["冷暖同時供給の有無"], None, None)
                    # 台数制御の有無
                    staging_control_flag = check_value(_norm(dataAC2[2],"ac_heat_source_number_control"), "様式2-5.熱源 "+ str(i+1) +"行目:「③台数制御の有無」", False, "無", "文字列", input_options["熱源台数制御"], None, None)

                    # 熱源群名称が入力されている箇所は、蓄熱有無を判定する。
                    if dataAC2[3] == "氷蓄熱" or dataAC2[3] == "水蓄熱(成層型)" or dataAC2[3] == "水蓄熱(混合型)":
                        storage_flag = True
                        oikake_flag  = False
                    elif dataAC2[3] == "追掛":
                        storage_flag = False
                        oikake_flag  = True
                    else:
                        storage_flag = False
                        oikake_flag  = False

                    if storage_flag:
                        modeKey_C = "冷房(蓄熱)"
                        modeKey_H = "暖房(蓄熱)"
                        StorageType = check_value(_norm(dataAC2[3], "ac_heat_storage_type"), "様式2-5.熱源 "+ str(i+1) +"行目:「④蓄熱システム（運転モード）」", True, None, "文字列", input_options["蓄熱の種類"], None, None)
                        StorageSize = check_value(dataAC2[4], "様式2-5.熱源 "+ str(i+1) +"行目:「⑤蓄熱システム（蓄熱容量）」", True, None, "数値", None, 0, None)                           
                    else:
                        modeKey_C = "冷房"
                        modeKey_H = "暖房"
                        StorageType = None
                        StorageSize = None


                    if (dataAC2[5] != ""): # 熱源機種名称が入力されている。 

                        # 熱源機種
                        HeatsourceType = check_value(_norm(dataAC2[5], "ac_heat_source_performance"), "様式2-5.熱源 "+ str(i+1) +"行目:「⑥熱源機種」", True, None, "文字列", input_options["熱源機種"], None, None)

                        if (dataAC2[6] != "") and (HeatsourceType in HeatSourcePerformance): # 冷熱源がある。

                            if HeatSourcePerformance[HeatsourceType]["冷房時の特性"]["燃料種類"] == "電力":    # 燃料種類が電力であれば
                                HeatsourceRatedPowerConsumption = \
                                    check_value(dataAC2[10], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                                Heatsource_sub_RatedPowerConsumption = \
                                    check_value(dataAC2[11], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                                HeatsourceRatedFuelConsumption  = 0
                            else:
                                HeatsourceRatedPowerConsumption = 0
                                Heatsource_sub_RatedPowerConsumption = \
                                    check_value(dataAC2[11], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                                HeatsourceRatedFuelConsumption = \
                                    check_value(dataAC2[10], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)

                            unit_spec = {
                                    "StorageType": StorageType,
                                    "StorageSize": StorageSize,
                                    "isStagingControl": staging_control_flag,
                                    "isSimultaneous_for_ver2" : isSimultaneous_flag,
                                    "Heatsource" :[
                                        {
                                            "HeatsourceType": HeatsourceType,
                                            "Number":
                                                check_value(dataAC2[7], "様式2-5.熱源 "+ str(i+1) +"行目:「⑧台数」", True, None, "数値", None, None, None),
                                            "SupplyWaterTempSummer": 
                                                check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                            "SupplyWaterTempMiddle":
                                                check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                            "SupplyWaterTempWinter":
                                                check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                            "HeatsourceRatedCapacity":
                                                check_value(dataAC2[9], "様式2-5.熱源 "+ str(i+1) +"行目:「⑩定格冷却能力」", True, None, "数値", None, None, None),
                                            "HeatsourceRatedPowerConsumption": HeatsourceRatedPowerConsumption,
                                            "HeatsourceRatedFuelConsumption": HeatsourceRatedFuelConsumption,
                                            "Heatsource_sub_RatedPowerConsumption": Heatsource_sub_RatedPowerConsumption,
                                            "PrimaryPumpPowerConsumption":
                                                check_value(dataAC2[12], "様式2-5.熱源 "+ str(i+1) +"行目:「⑬一次ポンプ定格消費電力」", False, 0, "数値", None, None, None),
                                            "PrimaryPumpContolType": "無",
                                            "CoolingTowerCapacity":
                                                check_value(dataAC2[13], "様式2-5.熱源 "+ str(i+1) +"行目:「⑭冷却塔定格冷却能力」", False, 0, "数値", None, None, None),
                                            "CoolingTowerFanPowerConsumption":
                                                check_value(dataAC2[14], "様式2-5.熱源 "+ str(i+1) +"行目:「⑮冷却塔ファン消費電力」", False, 0, "数値", None, None, None),
                                            "CoolingTowerPumpPowerConsumption":
                                                check_value(dataAC2[15], "様式2-5.熱源 "+ str(i+1) +"行目:「⑮冷却水ポンプ消費電力」", False, 0, "数値", None, None, None),
                                            "CoolingTowerContolType": "無",
                                            "Info":
                                                check_value(dataAC2[23], "様式2-5.熱源 "+ str(i+1) +"行目:「⑰備考」", False, None, "文字列", None, None, None),
                                        }
                                    ]
                                }

                            if unitKey in data["HeatsourceSystem"]:
                                data["HeatsourceSystem"][unitKey][modeKey_C] = unit_spec
                            else:
                                data["HeatsourceSystem"][unitKey] = {modeKey_C : unit_spec}

                        elif (HeatsourceType in HeatSourcePerformance):

                            # 熱源機器がない場合は、群の情報のみを入力する。
                            unit_spec = {
                                    "StorageType": StorageType,
                                    "StorageSize": StorageSize,
                                    "isStagingControl": staging_control_flag,
                                    "isSimultaneous_for_ver2" : isSimultaneous_flag,
                                    "Heatsource" :[],
                                }
                            if unitKey in data["HeatsourceSystem"]:
                                data["HeatsourceSystem"][unitKey][modeKey_C] = unit_spec
                            else:
                                data["HeatsourceSystem"][unitKey] = {modeKey_C : unit_spec}


                        if (dataAC2[16] != "") and (HeatsourceType in HeatSourcePerformance):     # 温熱源がある。
                            
                            if HeatSourcePerformance[HeatsourceType]["暖房時の特性"]["燃料種類"] == "電力":    # 燃料種類が電力であれば
                                HeatsourceRatedPowerConsumption = \
                                    check_value(dataAC2[20], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                                Heatsource_sub_RatedPowerConsumption = \
                                    check_value(dataAC2[21], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                                HeatsourceRatedFuelConsumption  = 0
                            else:
                                HeatsourceRatedPowerConsumption = 0
                                Heatsource_sub_RatedPowerConsumption = \
                                    check_value(dataAC2[21], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                                HeatsourceRatedFuelConsumption  = \
                                    check_value(dataAC2[20], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                                                                    

                            unit_spec =  {
                                "StorageType": StorageType,
                                "StorageSize": StorageSize,
                                "isStagingControl": staging_control_flag,
                                "isSimultaneous_for_ver2" : isSimultaneous_flag,
                                "Heatsource" :[
                                    {
                                        "HeatsourceType": HeatsourceType,
                                        "Number":
                                            check_value(dataAC2[17], "様式2-5.熱源 "+ str(i+1) +"行目:「⑧台数」", True, None, "数値", None, None, None),
                                        "SupplyWaterTempSummer":
                                            check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                        "SupplyWaterTempMiddle":
                                            check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                        "SupplyWaterTempWinter":
                                            check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                        "HeatsourceRatedCapacity":
                                            check_value(dataAC2[19], "様式2-5.熱源 "+ str(i+1) +"行目:「⑩定格冷却能力」", True, None, "数値", None, None, None),
                                        "HeatsourceRatedPowerConsumption": HeatsourceRatedPowerConsumption,
                                        "HeatsourceRatedFuelConsumption": HeatsourceRatedFuelConsumption,
                                        "Heatsource_sub_RatedPowerConsumption": Heatsource_sub_RatedPowerConsumption,
                                        "PrimaryPumpPowerConsumption":
                                            check_value(dataAC2[22], "様式2-5.熱源 "+ str(i+1) +"行目:「⑬一次ポンプ定格消費電力」", False, 0, "数値", None, None, None),
                                        "PrimaryPumpContolType": "無",
                                        "CoolingTowerCapacity": 0,
                                        "CoolingTowerFanPowerConsumption": 0,
                                        "CoolingTowerPumpPowerConsumption": 0,
                                        "CoolingTowerContolType": "無",
                                        "Info":
                                            check_value(dataAC2[23], "様式2-5.熱源 "+ str(i+1) +"行目:「⑰備考」", False, None, "文字列", None, None, None),
                                    }
                                ]
                            }

                            if unitKey in data["HeatsourceSystem"]:
                                data["HeatsourceSystem"][unitKey][modeKey_H] = unit_spec
                            else:
                                data["HeatsourceSystem"][unitKey] = {modeKey_H : unit_spec}

                        elif (HeatsourceType in HeatSourcePerformance):

                            # 熱源機器がない場合は、群の情報のみを入力する。
                            unit_spec = {
                                    "StorageType": StorageType,
                                    "StorageSize": StorageSize,
                                    "isStagingControl": staging_control_flag,
                                    "isSimultaneous_for_ver2" : isSimultaneous_flag,
                                    "Heatsource" :[],
                                }
                            if unitKey in data["HeatsourceSystem"]:
                                data["HeatsourceSystem"][unitKey][modeKey_H] = unit_spec
                            else:
                                data["HeatsourceSystem"][unitKey] = {modeKey_H : unit_spec}
                            

            elif (dataAC2[3] == "") or (dataAC2[3] == data["HeatsourceSystem"][unitKey][modeKey_C]["StorageType"] ) \
                or (dataAC2[3] == "追掛" and oikake_flag ) :  # 蓄熱運転モードが「空欄」もしくは「前行と同じ」である場合 → 熱源機種を追加（複数台設置）

                if (dataAC2[5] != ""): # 熱源機種名称が入力されている。 

                    # 熱源機種
                    HeatsourceType = check_value(_norm(dataAC2[5], "ac_heat_source_performance"), "様式2-5.熱源 "+ str(i+1) +"行目:「⑥熱源機種」", True, None, "文字列", input_options["熱源機種"], None, None)

                    if (dataAC2[6] != "") and (HeatsourceType in HeatSourcePerformance): # 冷熱源がある。

                        if HeatSourcePerformance[HeatsourceType]["冷房時の特性"]["燃料種類"] == "電力":    # 燃料種類が電力であれば
                            HeatsourceRatedPowerConsumption = \
                                check_value(dataAC2[10], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                            Heatsource_sub_RatedPowerConsumption = \
                                check_value(dataAC2[11], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                            HeatsourceRatedFuelConsumption  = 0
                        else:
                            HeatsourceRatedPowerConsumption = 0
                            Heatsource_sub_RatedPowerConsumption = \
                                check_value(dataAC2[11], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                            HeatsourceRatedFuelConsumption = \
                                check_value(dataAC2[10], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)


                        data["HeatsourceSystem"][unitKey][modeKey_C]["Heatsource"].append(
                            {
                                "HeatsourceType": HeatsourceType,
                                "Number":
                                    check_value(dataAC2[7], "様式2-5.熱源 "+ str(i+1) +"行目:「⑧台数」", True, None, "数値", None, None, None),
                                "SupplyWaterTempSummer": 
                                    check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                "SupplyWaterTempMiddle":
                                    check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                "SupplyWaterTempWinter":
                                    check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                "HeatsourceRatedCapacity":
                                    check_value(dataAC2[9], "様式2-5.熱源 "+ str(i+1) +"行目:「⑩定格冷却能力」", True, None, "数値", None, None, None),
                                "HeatsourceRatedPowerConsumption": HeatsourceRatedPowerConsumption,
                                "HeatsourceRatedFuelConsumption": HeatsourceRatedFuelConsumption,
                                "Heatsource_sub_RatedPowerConsumption": Heatsource_sub_RatedPowerConsumption,
                                "PrimaryPumpPowerConsumption":
                                    check_value(dataAC2[12], "様式2-5.熱源 "+ str(i+1) +"行目:「⑬一次ポンプ定格消費電力」", False, 0, "数値", None, None, None),
                                "PrimaryPumpContolType": "無",
                                "CoolingTowerCapacity":
                                    check_value(dataAC2[13], "様式2-5.熱源 "+ str(i+1) +"行目:「⑭冷却塔定格冷却能力」", False, 0, "数値", None, None, None),
                                "CoolingTowerFanPowerConsumption":
                                    check_value(dataAC2[14], "様式2-5.熱源 "+ str(i+1) +"行目:「⑮冷却塔ファン消費電力」", False, 0, "数値", None, None, None),
                                "CoolingTowerPumpPowerConsumption":
                                    check_value(dataAC2[15], "様式2-5.熱源 "+ str(i+1) +"行目:「⑮冷却水ポンプ消費電力」", False, 0, "数値", None, None, None),
                                "CoolingTowerContolType": "無",
                                "Info":
                                    check_value(dataAC2[23], "様式2-5.熱源 "+ str(i+1) +"行目:「⑰備考」", False, None, "文字列", None, None, None),
                            }
                        )

                    if (dataAC2[16] != "") and (HeatsourceType in HeatSourcePerformance):     # 温熱源がある。
                        
                        if HeatSourcePerformance[HeatsourceType]["暖房時の特性"]["燃料種類"] == "電力":    # 燃料種類が電力であれば
                            HeatsourceRatedPowerConsumption = \
                                check_value(dataAC2[20], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                            Heatsource_sub_RatedPowerConsumption = \
                                check_value(dataAC2[21], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                            HeatsourceRatedFuelConsumption  = 0
                        else:
                            HeatsourceRatedPowerConsumption = 0
                            Heatsource_sub_RatedPowerConsumption = \
                                check_value(dataAC2[21], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                            HeatsourceRatedFuelConsumption  = \
                                check_value(dataAC2[20], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                                                                

                        data["HeatsourceSystem"][unitKey][modeKey_H]["Heatsource"].append(
                            {
                                "HeatsourceType": HeatsourceType,
                                "Number":
                                    check_value(dataAC2[17], "様式2-5.熱源 "+ str(i+1) +"行目:「⑧台数」", True, None, "数値", None, None, None),
                                "SupplyWaterTempSummer":
                                    check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                "SupplyWaterTempMiddle":
                                    check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                "SupplyWaterTempWinter":
                                    check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                "HeatsourceRatedCapacity":
                                    check_value(dataAC2[19], "様式2-5.熱源 "+ str(i+1) +"行目:「⑩定格冷却能力」", True, None, "数値", None, None, None),
                                "HeatsourceRatedPowerConsumption": HeatsourceRatedPowerConsumption,
                                "HeatsourceRatedFuelConsumption": HeatsourceRatedFuelConsumption,
                                "Heatsource_sub_RatedPowerConsumption": Heatsource_sub_RatedPowerConsumption,
                                "PrimaryPumpPowerConsumption":
                                    check_value(dataAC2[22], "様式2-5.熱源 "+ str(i+1) +"行目:「⑬一次ポンプ定格消費電力」", False, 0, "数値", None, None, None),
                                "PrimaryPumpContolType": "無",
                                "CoolingTowerCapacity": 0,
                                "CoolingTowerFanPowerConsumption": 0,
                                "CoolingTowerPumpPowerConsumption": 0,
                                "CoolingTowerContolType": "無",
                                "Info":
                                    check_value(dataAC2[23], "様式2-5.熱源 "+ str(i+1) +"行目:「⑰備考」", False, None, "文字列", None, None, None),
                            }
                        )

            elif (dataAC2[3] != ""):  # 熱源機種を追加（複数のモードがある場合）

                # 熱源群名称が入力されている箇所は、蓄熱有無を判定する。
                if dataAC2[3] == "氷蓄熱" or dataAC2[3] == "水蓄熱(成層型)" or dataAC2[3] == "水蓄熱(混合型)":
                    storage_flag = True
                    oikake_flag  = False
                elif dataAC2[3] == "追掛":
                    storage_flag = False
                    oikake_flag  = True
                else:
                    storage_flag = False
                    oikake_flag  = False
                    
                if storage_flag:
                    modeKey_C = "冷房(蓄熱)"
                    modeKey_H = "暖房(蓄熱)"
                    StorageType = check_value(_norm(dataAC2[3], "ac_heat_storage_type"), "様式2-5.熱源 "+ str(i+1) +"行目:「④蓄熱システム（運転モード）」", True, None, "文字列", input_options["蓄熱の種類"], None, None)
                    StorageSize = check_value(dataAC2[4], "様式2-5.熱源 "+ str(i+1) +"行目:「⑤蓄熱システム（蓄熱容量）」", True, None, "数値", None, 0, None)                           
                else:
                    modeKey_C = "冷房"
                    modeKey_H = "暖房"
                    StorageType = None
            
                if (dataAC2[5] != ""): # 熱源機種名称が入力されている。 

                    # 熱源機種
                    HeatsourceType = check_value(_norm(dataAC2[5], "ac_heat_source_performance"), "様式2-5.熱源 "+ str(i+1) +"行目:「⑥熱源機種」", True, None, "文字列", input_options["熱源機種"], None, None)

                    if (dataAC2[6] != "") and (HeatsourceType in HeatSourcePerformance): # 冷熱源がある。

                        if HeatSourcePerformance[HeatsourceType]["冷房時の特性"]["燃料種類"] == "電力":    # 燃料種類が電力であれば
                            HeatsourceRatedPowerConsumption = \
                                check_value(dataAC2[10], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                            Heatsource_sub_RatedPowerConsumption = \
                                check_value(dataAC2[11], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                            HeatsourceRatedFuelConsumption  = 0
                        else:
                            HeatsourceRatedPowerConsumption = 0
                            Heatsource_sub_RatedPowerConsumption = \
                                check_value(dataAC2[11], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                            HeatsourceRatedFuelConsumption = \
                                check_value(dataAC2[10], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)

                        unit_spec = {
                                "StorageType": StorageType,
                                "StorageSize": StorageSize,
                                "isStagingControl": staging_control_flag,
                                "isSimultaneous_for_ver2" : isSimultaneous_flag,
                                "Heatsource" :[
                                    {
                                        "HeatsourceType": HeatsourceType,
                                        "Number":
                                            check_value(dataAC2[7], "様式2-5.熱源 "+ str(i+1) +"行目:「⑧台数」", True, None, "数値", None, None, None),
                                        "SupplyWaterTempSummer": 
                                            check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                        "SupplyWaterTempMiddle":
                                            check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                        "SupplyWaterTempWinter":
                                            check_value(dataAC2[8], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                        "HeatsourceRatedCapacity":
                                            check_value(dataAC2[9], "様式2-5.熱源 "+ str(i+1) +"行目:「⑩定格冷却能力」", True, None, "数値", None, None, None),
                                        "HeatsourceRatedPowerConsumption": HeatsourceRatedPowerConsumption,
                                        "HeatsourceRatedFuelConsumption": HeatsourceRatedFuelConsumption,
                                        "Heatsource_sub_RatedPowerConsumption": Heatsource_sub_RatedPowerConsumption,
                                        "PrimaryPumpPowerConsumption":
                                            check_value(dataAC2[12], "様式2-5.熱源 "+ str(i+1) +"行目:「⑬一次ポンプ定格消費電力」", False, 0, "数値", None, None, None),
                                        "PrimaryPumpContolType": "無",
                                        "CoolingTowerCapacity":
                                            check_value(dataAC2[13], "様式2-5.熱源 "+ str(i+1) +"行目:「⑭冷却塔定格冷却能力」", False, 0, "数値", None, None, None),
                                        "CoolingTowerFanPowerConsumption":
                                            check_value(dataAC2[14], "様式2-5.熱源 "+ str(i+1) +"行目:「⑮冷却塔ファン消費電力」", False, 0, "数値", None, None, None),
                                        "CoolingTowerPumpPowerConsumption":
                                            check_value(dataAC2[15], "様式2-5.熱源 "+ str(i+1) +"行目:「⑮冷却水ポンプ消費電力」", False, 0, "数値", None, None, None),
                                        "CoolingTowerContolType": "無",
                                        "Info":
                                            check_value(dataAC2[23], "様式2-5.熱源 "+ str(i+1) +"行目:「⑰備考」", False, None, "文字列", None, None, None),
                                    }
                                ]
                            }

                        if unitKey in data["HeatsourceSystem"]:
                            data["HeatsourceSystem"][unitKey][modeKey_C] = unit_spec
                        else:
                            data["HeatsourceSystem"][unitKey] = {modeKey_C : unit_spec}

                    elif (HeatsourceType in HeatSourcePerformance):

                        # 熱源機器がない場合は、群の情報のみを入力する。
                        unit_spec = {
                                "StorageType": StorageType,
                                "StorageSize": StorageSize,
                                "isStagingControl": staging_control_flag,
                                "isSimultaneous_for_ver2" : isSimultaneous_flag,
                                "Heatsource" :[],
                            }
                        if unitKey in data["HeatsourceSystem"]:
                            data["HeatsourceSystem"][unitKey][modeKey_C] = unit_spec
                        else:
                            data["HeatsourceSystem"][unitKey] = {modeKey_C : unit_spec}


                    if (dataAC2[16] != "") and (HeatsourceType in HeatSourcePerformance):     # 温熱源がある。
                        
                        if HeatSourcePerformance[HeatsourceType]["暖房時の特性"]["燃料種類"] == "電力":    # 燃料種類が電力であれば
                            HeatsourceRatedPowerConsumption = \
                                check_value(dataAC2[20], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                            Heatsource_sub_RatedPowerConsumption = \
                                check_value(dataAC2[21], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                            HeatsourceRatedFuelConsumption  = 0
                        else:
                            HeatsourceRatedPowerConsumption = 0
                            Heatsource_sub_RatedPowerConsumption = \
                                check_value(dataAC2[21], "様式2-5.熱源 "+ str(i+1) +"行目:「⑫補機定格消費電力」", False, 0, "数値", None, None, None)
                            HeatsourceRatedFuelConsumption  = \
                                check_value(dataAC2[20], "様式2-5.熱源 "+ str(i+1) +"行目:「⑪主機定格消費エネルギー」", False, 0, "数値", None, None, None)
                                                                

                        unit_spec =  {
                            "StorageType": StorageType,
                            "StorageSize": StorageSize,
                            "isStagingControl": staging_control_flag,
                            "isSimultaneous_for_ver2" : isSimultaneous_flag,
                            "Heatsource" :[
                                {
                                    "HeatsourceType": HeatsourceType,
                                    "Number":
                                        check_value(dataAC2[17], "様式2-5.熱源 "+ str(i+1) +"行目:「⑧台数」", True, None, "数値", None, None, None),
                                    "SupplyWaterTempSummer":
                                        check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                    "SupplyWaterTempMiddle":
                                        check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                    "SupplyWaterTempWinter":
                                        check_value(dataAC2[18], "様式2-5.熱源 "+ str(i+1) +"行目:「⑨送水温度」", False, None, "数値", None, None, None),
                                    "HeatsourceRatedCapacity":
                                        check_value(dataAC2[19], "様式2-5.熱源 "+ str(i+1) +"行目:「⑩定格冷却能力」", True, None, "数値", None, None, None),
                                    "HeatsourceRatedPowerConsumption": HeatsourceRatedPowerConsumption,
                                    "HeatsourceRatedFuelConsumption": HeatsourceRatedFuelConsumption,
                                    "Heatsource_sub_RatedPowerConsumption": Heatsource_sub_RatedPowerConsumption,
                                    "PrimaryPumpPowerConsumption":
                                        check_value(dataAC2[22], "様式2-5.熱源 "+ str(i+1) +"行目:「⑬一次ポンプ定格消費電力」", False, 0, "数値", None, None, None),
                                    "PrimaryPumpContolType": "無",
                                    "CoolingTowerCapacity": 0,
                                    "CoolingTowerFanPowerConsumption": 0,
                                    "CoolingTowerPumpPowerConsumption": 0,
                                    "CoolingTowerContolType": "無",
                                    "Info":
                                        check_value(dataAC2[23], "様式2-5.熱源 "+ str(i+1) +"行目:「⑰備考」", False, None, "文字列", None, None, None),
                                }
                            ]
                        }

                        if unitKey in data["HeatsourceSystem"]:
                            data["HeatsourceSystem"][unitKey][modeKey_H] = unit_spec
                        else:
                            data["HeatsourceSystem"][unitKey] = {modeKey_H : unit_spec}

                    elif (HeatsourceType in HeatSourcePerformance):

                        # 熱源機器がない場合は、群の情報のみを入力する。
                        unit_spec = {
                                "StorageType": StorageType,
                                "StorageSize": StorageSize,
                                "isStagingControl": staging_control_flag,
                                "isSimultaneous_for_ver2" : isSimultaneous_flag,
                                "Heatsource" :[],
                            }
                        if unitKey in data["HeatsourceSystem"]:
                            data["HeatsourceSystem"][unitKey][modeKey_H] = unit_spec
                        else:
                            data["HeatsourceSystem"][unitKey] = {modeKey_H : unit_spec}

    #----------------------------------
    # 様式2-6 二次ポンプ入力シート の読み込み
    #----------------------------------
    sheet_AC3 = _find_form_sheet(wb, "F2-6")
    if sheet_AC3 is not None:
        
        # 初期化
        unitKey = None
        modeKey = None

        # 行のループ
        for i in range(10,sheet_AC3.nrows):

            # シートから「行」の読み込み
            dataAC3 = sheet_AC3.row_values(i)

            # 二次ポンプ群名称と運転モードが空欄でない場合
            if (dataAC3[0] != "") and ( (dataAC3[2] != "") or (dataAC3[3] != "") ):      
                
                unitKey = check_value(dataAC3[0], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「①二次ポンプ群名称」", True, None, "文字列", None, None, None)

                if unitKey in data["SecondaryPumpSystem"]:

                    validation["error"].append( "様式2-6.二次ポンプ:「①二次ポンプ群名称」に重複があります（"+ str(i+1) +"行目「"+ unitKey +"」）。")

                else:

                    if dataAC3[2] != "":

                        modeKey = "冷房"

                        unit_spec = {
                                "TemperatureDifference":
                                    check_value(dataAC3[2], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「③冷房時温度差」", True, None, "数値", None, 0, None),
                                "isStagingControl": 
                                    check_value(_norm(dataAC3[1], "ac_pump_number_control"), "様式2-6.二次ポンプ "+ str(i+1) +"行目:「②台数制御の有無」", False, "無", "文字列", input_options["ポンプ台数制御"], None, None),
                                "SecondaryPump" :[
                                    {
                                        "Number" :
                                            check_value(dataAC3[5], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑤台数」", True, None, "数値", None, 0, None),
                                        "RatedWaterFlowRate":
                                            check_value(dataAC3[6], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑥定格流量」", True, None, "数値", None, 0, None),
                                        "RatedPowerConsumption":
                                            check_value(dataAC3[7], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑦定格消費電力」", True, None, "数値", None, 0, None),
                                        "ContolType":
                                            check_value(_norm(dataAC3[8], "ac_pump_flow_control"), "様式2-6.二次ポンプ"+ str(i+1) +"行目:「⑧流量制御方式」", False, "無", "文字列", input_options["流量制御方式"], None, None),
                                        "MinOpeningRate":
                                            check_value(dataAC3[9], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑨変流量時最小流量比」", False, None, "数値", None, 0, 100),
                                        "Info":                                        
                                            check_value(dataAC3[10], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑩備考」", False, None, "文字列", None, None, None),
                                    }
                                ]
                            }

                        if unitKey in data["SecondaryPumpSystem"]:
                            data["SecondaryPumpSystem"][unitKey][modeKey] = unit_spec
                        else:
                            data["SecondaryPumpSystem"][unitKey] = { modeKey : unit_spec }
                
                    if dataAC3[3] != "":

                        modeKey = "暖房"

                        unit_spec = {
                                "TemperatureDifference":
                                    check_value(dataAC3[3], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「③暖房時温度差」", True, None, "数値", None, 0, None),
                                "isStagingControl": 
                                    check_value(_norm(dataAC3[1], "ac_pump_number_control"), "様式2-6.二次ポンプ "+ str(i+1) +"行目:「②台数制御の有無」", False, "無", "文字列", input_options["ポンプ台数制御"], None, None),
                                "SecondaryPump" :[
                                    {
                                        "Number" :
                                            check_value(dataAC3[5], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑤台数」", True, None, "数値", None, 0, None),
                                        "RatedWaterFlowRate":
                                            check_value(dataAC3[6], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑥定格流量」", True, None, "数値", None, 0, None),
                                        "RatedPowerConsumption":
                                            check_value(dataAC3[7], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑦定格消費電力」", True, None, "数値", None, 0, None),
                                        "ContolType":
                                            check_value(_norm(dataAC3[8], "ac_pump_flow_control"), "様式2-6.二次ポンプ"+ str(i+1) +"行目:「⑧流量制御方式」", False, "無", "文字列", input_options["流量制御方式"], None, None),
                                        "MinOpeningRate":
                                            check_value(dataAC3[9], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑨変流量時最小流量比」", False, None, "数値", None, 0, 100),
                                        "Info":                                        
                                            check_value(dataAC3[10], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑩備考」", False, None, "文字列", None, None, None),
                                    }
                                ]
                            }

                        if unitKey in data["SecondaryPumpSystem"]:
                            data["SecondaryPumpSystem"][unitKey][modeKey] = unit_spec
                        else:
                            data["SecondaryPumpSystem"][unitKey] = { modeKey : unit_spec }
                            

            elif (dataAC3[0] == "") and (dataAC3[4] != "") and (unitKey in data["SecondaryPumpSystem"]):

                if "冷房" in data["SecondaryPumpSystem"][unitKey]:

                    data["SecondaryPumpSystem"][unitKey]["冷房"]["SecondaryPump"].append(
                        {
                            "Number" :
                                check_value(dataAC3[5], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑤台数」", True, None, "数値", None, 0, None),
                            "RatedWaterFlowRate":
                                check_value(dataAC3[6], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑥定格流量」", True, None, "数値", None, 0, None),
                            "RatedPowerConsumption":
                                check_value(dataAC3[7], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑦定格消費電力」", True, None, "数値", None, 0, None),
                            "ContolType":
                                check_value(_norm(dataAC3[8], "ac_pump_flow_control"), "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑧流量制御方式」", False, "無", "文字列", input_options["流量制御方式"], None, None),
                            "MinOpeningRate":
                                check_value(dataAC3[9], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑨変流量時最小流量比」", False, None, "数値", None, 0, 100),
                            "Info":                                        
                                check_value(dataAC3[10], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑩備考」", False, None, "文字列", None, None, None),
                        }
                    )

                if "暖房" in data["SecondaryPumpSystem"][unitKey]:

                    data["SecondaryPumpSystem"][unitKey]["暖房"]["SecondaryPump"].append(
                        {
                            "Number" :
                                check_value(dataAC3[5], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑤台数」", True, None, "数値", None, 0, None),
                            "RatedWaterFlowRate":
                                check_value(dataAC3[6], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑥定格流量」", True, None, "数値", None, 0, None),
                            "RatedPowerConsumption":
                                check_value(dataAC3[7], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑦定格消費電力」", True, None, "数値", None, 0, None),
                            "ContolType":
                                check_value(_norm(dataAC3[8], "ac_pump_flow_control"), "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑧流量制御方式」", False, "無", "文字列", input_options["流量制御方式"], None, None),
                            "MinOpeningRate":
                                check_value(dataAC3[9], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑨変流量時最小流量比」", False, None, "数値", None, 0, 100),
                            "Info":                                        
                                check_value(dataAC3[10], "様式2-6.二次ポンプ "+ str(i+1) +"行目:「⑩備考」", False, None, "文字列", None, None, None),
                        }
                    )
    
    #----------------------------------
    # 様式2-7 空調機入力シート の読み込み
    #----------------------------------
    sheet_AC4 = _find_form_sheet(wb, "F2-7")
    ahu_source_rows = {}
    if sheet_AC4 is not None:

        def reference_group_name(value, label, options):
            # 基準設定仕様が入力されている場合は、チェックをスキップする。
            if value == REFERENCE_MARKER:
                return value
            return check_value(value, label, False, None, "文字列", options, None, None)

        # 初期化
        unitKey = None

        # シート名称
        sheet_AC4_name = sheet_AC4.row_values(0)[0]

        # 行のループ
        for i in range(10,sheet_AC4.nrows):

            # シートから「行」の読み込み
            dataAC4 = sheet_AC4.row_values(i)

            # 空調機群名称が空欄でない場合
            if (dataAC4[0] != ""):      
                
                unitKey = check_value(dataAC4[0], "様式2-7.空調機 "+ str(i+1) +"行目:「①空調機群名称」", True, None, "文字列", None, None, None)
                
                if unitKey in data["AirHandlingSystem"]:

                    validation["error"].append( "様式2-7.空調機:「①空調機群名称」に重複があります（"+ str(i+1) +"行目「"+ unitKey +"」）。")

                else:

                    ahu_source_rows[unitKey] = i + 1
                    E_fan1 = check_value(dataAC4[6], "様式2-7.空調機 "+ str(i+1) +"行目:「⑦送風機定格消費電力（給気）」", False, 0, "数値", None, 0, None)
                    E_fan2 = check_value(dataAC4[7], "様式2-7.空調機 "+ str(i+1) +"行目:「⑧送風機定格消費電力（還気）」", False, 0, "数値", None, 0, None)
                    E_fan3 = check_value(dataAC4[8], "様式2-7.空調機 "+ str(i+1) +"行目:「⑨送風機定格消費電力（外気）」", False, 0, "数値", None, 0, None)
                    E_fan4 = check_value(dataAC4[9], "様式2-7.空調機 "+ str(i+1) +"行目:「⑩送風機定格消費電力（排気）」", False, 0, "数値", None, 0, None)

                    if sheet_AC4_name[-5:] == "Rev.2":      # 2024年4月 全熱交換器の列が追加

                        if dataAC4[14] == "全熱交換器あり・様式2-9記載あり":
                            validation["error"].append( "様式2-7.空調機:「⑮全熱交換器の有無」の選択肢が「全熱交換器あり・様式2-9記載あり」である場合は計算ができません。")

                        data["AirHandlingSystem"][unitKey] = {
                            "isEconomizer": 
                                check_value(_norm(dataAC4[13], "ac_ahu_outdoor_cooling"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑭外気冷房の有無」", False, "無", "文字列", input_options["外気冷房の有無"], None, None), 
                            "EconomizerMaxAirVolume":
                                check_value(dataAC4[5], "様式2-7.空調機 "+ str(i+1) +"行目:「⑥設計最大外気風量」", False, 0, "数値", None, None, None), 
                            "isOutdoorAirCut":
                                check_value(_norm(dataAC4[12], "ac_ahu_outdoor_intake_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑬予熱時外気取り入れ停止の有無」", False, "無", "文字列", input_options["外気取入制御の有無"], None, None),
                            "Pump_cooling": 
                                reference_group_name(dataAC4[21], "様式2-7.空調機 "+ str(i+1) +"行目:「㉒二次ポンプ群名称（冷熱）」", data["SecondaryPumpSystem"]),
                            "Pump_heating":
                                reference_group_name(dataAC4[22], "様式2-7.空調機 "+ str(i+1) +"行目:「㉓二次ポンプ群名称（温熱）」", data["SecondaryPumpSystem"]),
                            "HeatSource_cooling":
                                reference_group_name(dataAC4[23], "様式2-7.空調機 "+ str(i+1) +"行目:「㉔熱源群名称（冷熱）」", data["HeatsourceSystem"]),
                            "HeatSource_heating":
                                reference_group_name(dataAC4[24], "様式2-7.空調機 "+ str(i+1) +"行目:「㉕熱源群名称（温熱）」", data["HeatsourceSystem"]),
                            "AirHandlingUnit" :[
                                {
                                    "Type":
                                        check_value(_norm(dataAC4[2], "ac_ahu_type"), "様式2-7.空調機 "+ str(i+1) +"行目:「③空調機タイプ」", True, None, "文字列", input_options["空調機タイプ"], None, None), 
                                    "Number":
                                        check_value(dataAC4[1], "様式2-7.空調機 "+ str(i+1) +"行目:「②台数」", True, None, "数値", None, None, None), 
                                    "RatedCapacityCooling":
                                        check_value(dataAC4[3], "様式2-7.空調機 "+ str(i+1) +"行目:「④定格冷却能力」", False, None, "数値", None, None, None),                                 
                                    "RatedCapacityHeating":
                                        check_value(dataAC4[4], "様式2-7.空調機 "+ str(i+1) +"行目:「⑤定格加熱能力」", False, None, "数値", None, None, None), 
                                    "FanType": None,
                                    "FanAirVolume":
                                        check_value(dataAC4[16], "様式2-7.空調機 "+ str(i+1) +"行目:「⑰全熱交換器の設計風量」", False, None, "数値", None, None, None),    
                                    "FanPowerConsumption": E_fan1+E_fan2+E_fan3+E_fan4,
                                    "FanControlType":
                                        check_value(_norm(dataAC4[10], "ac_ahu_air_volume_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑪風量制御方式」", False, "無", "文字列", input_options["流量制御方式"], None, None),
                                    "FanMinOpeningRate":
                                        check_value(dataAC4[11], "様式2-7.空調機 "+ str(i+1) +"行目:「⑫変風量時最小風量比」", False, None, "数値", None, 0, 100),                                   
                                    "AirHeatExchangeRatioCooling":
                                        check_value(dataAC4[17], "様式2-7.空調機 "+ str(i+1) +"行目:「⑱全熱交換効率（冷房時）」", False, None, "数値", None, 0, 100),
                                    "AirHeatExchangeRatioHeating":
                                        check_value(dataAC4[18], "様式2-7.空調機 "+ str(i+1) +"行目:「⑲全熱交換効率（暖房時）」", False, None, "数値", None, 0, 100),
                                    "AirHeatExchangerEffectiveAirVolumeRatio": None,
                                    "AirHeatExchangerControl":
                                        check_value(_norm(dataAC4[19], "ac_ahu_heat_exchanger_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑳自動換気切替機能の有無」", False, "無", "文字列", input_options["自動換気切替機能の有無"], None, None),
                                    "AirHeatExchangerPowerConsumption":
                                        check_value(dataAC4[20], "様式2-7.空調機 "+ str(i+1) +"行目:「㉑ローター消費電力」", False, None, "数値", None, 0, None),
                                    "Info":
                                        check_value(dataAC4[25], "様式2-7.空調機 "+ str(i+1) +"行目:「㉕備考」", False, None, "文字列", None, None, None),
                                    "isAirHeatExchanger": check_value(_norm(dataAC4[14], "ac_ahu_heat_exchanger"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑮全熱交換器の有無」", False, "無", "文字列", input_options["全熱交換器の種別"], None, None),
                                    "AirHeatExchanger_name": check_value(dataAC4[15], "様式2-7.空調機 "+ str(i+1) +"行目:「⑯全熱交換器の名称」", False, "無", "文字列", None, None, None),
                                }
                            ]
                        }
                    
                    else:

                        data["AirHandlingSystem"][unitKey] = {
                            "isEconomizer": 
                                check_value(_norm(dataAC4[13], "ac_ahu_outdoor_cooling"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑭外気冷房の有無」", False, "無", "文字列", input_options["外気冷房の有無"], None, None), 
                            "EconomizerMaxAirVolume":
                                check_value(dataAC4[5], "様式2-7.空調機 "+ str(i+1) +"行目:「⑥設計最大外気風量」", False, 0, "数値", None, None, None), 
                            "isOutdoorAirCut":
                                check_value(_norm(dataAC4[12], "ac_ahu_outdoor_intake_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑬予熱時外気取り入れ停止の有無」", False, "無", "文字列", input_options["外気取入制御の有無"], None, None),
                            "Pump_cooling": 
                                reference_group_name(dataAC4[19], "様式2-7.空調機 "+ str(i+1) +"行目:「⑳二次ポンプ群名称（冷熱）」", data["SecondaryPumpSystem"]),
                            "Pump_heating":
                                reference_group_name(dataAC4[20], "様式2-7.空調機 "+ str(i+1) +"行目:「㉑二次ポンプ群名称（温熱）」", data["SecondaryPumpSystem"]),
                            "HeatSource_cooling":
                                reference_group_name(dataAC4[21], "様式2-7.空調機 "+ str(i+1) +"行目:「㉒熱源群名称（冷熱）」", data["HeatsourceSystem"]),
                            "HeatSource_heating":
                                reference_group_name(dataAC4[22], "様式2-7.空調機 "+ str(i+1) +"行目:「㉓熱源群名称（温熱）」", data["HeatsourceSystem"]),
                            "AirHandlingUnit" :[
                                {
                                    "Type":
                                        check_value(_norm(dataAC4[2], "ac_ahu_type"), "様式2-7.空調機 "+ str(i+1) +"行目:「③空調機タイプ」", True, None, "文字列", input_options["空調機タイプ"], None, None), 
                                    "Number":
                                        check_value(dataAC4[1], "様式2-7.空調機 "+ str(i+1) +"行目:「②台数」", True, None, "数値", None, None, None), 
                                    "RatedCapacityCooling":
                                        check_value(dataAC4[3], "様式2-7.空調機 "+ str(i+1) +"行目:「④定格冷却能力」", False, None, "数値", None, None, None),                                 
                                    "RatedCapacityHeating":
                                        check_value(dataAC4[4], "様式2-7.空調機 "+ str(i+1) +"行目:「⑤定格加熱能力」", False, None, "数値", None, None, None), 
                                    "FanType": None,
                                    "FanAirVolume":
                                        check_value(dataAC4[15], "様式2-7.空調機 "+ str(i+1) +"行目:「⑯全熱交換器の設計風量」", False, None, "数値", None, None, None),    
                                    "FanPowerConsumption": E_fan1+E_fan2+E_fan3+E_fan4,
                                    "FanControlType":
                                        check_value(_norm(dataAC4[10], "ac_ahu_air_volume_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑪風量制御方式」", False, "無", "文字列", input_options["流量制御方式"], None, None),
                                    "FanMinOpeningRate":
                                        check_value(dataAC4[11], "様式2-7.空調機 "+ str(i+1) +"行目:「⑫変風量時最小風量比」", False, None, "数値", None, 0, 100),                                   
                                    "AirHeatExchangeRatioCooling":
                                        check_value(dataAC4[16], "様式2-7.空調機 "+ str(i+1) +"行目:「⑰全熱交換効率」", False, None, "数値", None, 0, 100),
                                    "AirHeatExchangeRatioHeating":
                                        check_value(dataAC4[16], "様式2-7.空調機 "+ str(i+1) +"行目:「⑰全熱交換効率」", False, None, "数値", None, 0, 100),
                                    "AirHeatExchangerEffectiveAirVolumeRatio": None,
                                    "AirHeatExchangerControl":
                                        check_value(_norm(dataAC4[17], "ac_ahu_heat_exchanger_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑱自動換気切替機能の有無」", False, "無", "文字列", input_options["自動換気切替機能の有無"], None, None),
                                    "AirHeatExchangerPowerConsumption":
                                        check_value(dataAC4[18], "様式2-7.空調機 "+ str(i+1) +"行目:「⑲ローター消費電力」", False, None, "数値", None, 0, None),
                                    "Info":
                                        check_value(dataAC4[23], "様式2-7.空調機 "+ str(i+1) +"行目:「㉔備考」", False, None, "文字列", None, None, None),
                                    "isAirHeatExchanger": check_value(_norm(dataAC4[14], "ac_ahu_heat_exchanger"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑮全熱交換器の有無」", False, "無", "文字列", input_options["全熱交換器の種別"], None, None),
                                    "AirHeatExchanger_name": None,
                                }
                            ]
                        }

            elif (dataAC4[2] != "") and (unitKey in data["AirHandlingSystem"]):     

                E_fan1 = check_value(dataAC4[6], "様式2-7.空調機 "+ str(i+1) +"行目:「⑦送風機定格消費電力（給気）」", False, 0, "数値", None, 0, None)
                E_fan2 = check_value(dataAC4[7], "様式2-7.空調機 "+ str(i+1) +"行目:「⑧送風機定格消費電力（還気）」", False, 0, "数値", None, 0, None)
                E_fan3 = check_value(dataAC4[8], "様式2-7.空調機 "+ str(i+1) +"行目:「⑨送風機定格消費電力（外気）」", False, 0, "数値", None, 0, None)
                E_fan4 = check_value(dataAC4[9], "様式2-7.空調機 "+ str(i+1) +"行目:「⑩送風機定格消費電力（排気）」", False, 0, "数値", None, 0, None)

                if sheet_AC4_name[-5:] == "Rev.2":      # 2024年4月 全熱交換器の列が追加

                    if _norm(dataAC4[14], "ac_ahu_heat_exchanger") == "全熱交換器あり・様式2-9記載あり":
                        validation["error"].append( "様式2-7.空調機:「⑮全熱交換器の有無」の選択肢が「全熱交換器あり・様式2-9記載あり」である場合は計算ができません。")

                    data["AirHandlingSystem"][unitKey]["AirHandlingUnit"].append(
                        {
                            "Type":
                                check_value(_norm(dataAC4[2], "ac_ahu_type"), "様式2-7.空調機 "+ str(i+1) +"行目:「③空調機タイプ」", True, None, "文字列", input_options["空調機タイプ"], None, None), 
                            "Number":
                                check_value(dataAC4[1], "様式2-7.空調機 "+ str(i+1) +"行目:「②台数」", True, None, "数値", None, None, None), 
                            "RatedCapacityCooling":
                                check_value(dataAC4[3], "様式2-7.空調機 "+ str(i+1) +"行目:「④定格冷却能力」", False, None, "数値", None, None, None),                                 
                            "RatedCapacityHeating":
                                check_value(dataAC4[4], "様式2-7.空調機 "+ str(i+1) +"行目:「⑤定格加熱能力」", False, None, "数値", None, None, None), 
                            "FanType": None,
                            "FanAirVolume":
                                check_value(dataAC4[16], "様式2-7.空調機 "+ str(i+1) +"行目:「⑰全熱交換器の設計風量」", False, None, "数値", None, None, None),    
                            "FanPowerConsumption": E_fan1+E_fan2+E_fan3+E_fan4,
                            "FanControlType":
                                check_value(_norm(dataAC4[10], "ac_ahu_air_volume_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑪風量制御方式」", False, "無", "文字列", input_options["流量制御方式"], None, None),
                            "FanMinOpeningRate":
                                check_value(dataAC4[11], "様式2-7.空調機 "+ str(i+1) +"行目:「⑫変風量時最小風量比」", False, None, "数値", None, 0, 100),                                   
                            "AirHeatExchangeRatioCooling":
                                check_value(dataAC4[17], "様式2-7.空調機 "+ str(i+1) +"行目:「⑱全熱交換効率（冷房時）」", False, None, "数値", None, 0, 100),
                            "AirHeatExchangeRatioHeating":
                                check_value(dataAC4[18], "様式2-7.空調機 "+ str(i+1) +"行目:「⑲全熱交換効率（暖房時）」", False, None, "数値", None, 0, 100),
                            "AirHeatExchangerEffectiveAirVolumeRatio": None,
                            "AirHeatExchangerControl":
                                check_value(_norm(dataAC4[19], "ac_ahu_heat_exchanger_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑳自動換気切替機能の有無」", False, "無", "文字列", input_options["自動換気切替機能の有無"], None, None),
                            "AirHeatExchangerPowerConsumption":
                                check_value(dataAC4[20], "様式2-7.空調機 "+ str(i+1) +"行目:「㉑ローター消費電力」", False, None, "数値", None, 0, None),
                            "Info":
                                check_value(dataAC4[25], "様式2-7.空調機 "+ str(i+1) +"行目:「㉕備考」", False, None, "文字列", None, None, None),
                            "isAirHeatExchanger": check_value(_norm(dataAC4[14], "ac_ahu_heat_exchanger"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑮全熱交換器の有無」", False, "無", "文字列", input_options["全熱交換器の種別"], None, None),
                            "AirHeatExchanger_name": check_value(dataAC4[15], "様式2-7.空調機 "+ str(i+1) +"行目:「⑯全熱交換器の名称」", False, "無", "文字列", None, None, None),
                        }
                    )

                else:

                    data["AirHandlingSystem"][unitKey]["AirHandlingUnit"].append(
                        {
                            "Type":
                                check_value(_norm(dataAC4[2], "ac_ahu_type"), "様式2-7.空調機 "+ str(i+1) +"行目:「③空調機タイプ」", True, None, "文字列", input_options["空調機タイプ"], None, None), 
                            "Number":
                                check_value(dataAC4[1], "様式2-7.空調機 "+ str(i+1) +"行目:「②台数」", True, None, "数値", None, None, None), 
                            "RatedCapacityCooling":
                                check_value(dataAC4[3], "様式2-7.空調機 "+ str(i+1) +"行目:「④定格冷却能力」", False, None, "数値", None, None, None),                                 
                            "RatedCapacityHeating":
                                check_value(dataAC4[4], "様式2-7.空調機 "+ str(i+1) +"行目:「⑤定格加熱能力」", False, None, "数値", None, None, None), 
                            "FanType": None,
                            "FanAirVolume":
                                check_value(dataAC4[15], "様式2-7.空調機 "+ str(i+1) +"行目:「⑯全熱交換器の設計風量」", False, None, "数値", None, None, None),    
                            "FanPowerConsumption": E_fan1+E_fan2+E_fan3+E_fan4,
                            "FanControlType":
                                check_value(_norm(dataAC4[10], "ac_ahu_air_volume_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑪風量制御方式」", False, "無", "文字列", input_options["流量制御方式"], None, None),
                            "FanMinOpeningRate":
                                check_value(dataAC4[11], "様式2-7.空調機 "+ str(i+1) +"行目:「⑫変風量時最小風量比」", False, None, "数値", None, 0, 100),                                   
                            "AirHeatExchangeRatioCooling":
                                check_value(dataAC4[16], "様式2-7.空調機 "+ str(i+1) +"行目:「⑰全熱交換効率」", False, None, "数値", None, 0, 100),
                            "AirHeatExchangeRatioHeating":
                                check_value(dataAC4[16], "様式2-7.空調機 "+ str(i+1) +"行目:「⑰全熱交換効率」", False, None, "数値", None, 0, 100),
                            "AirHeatExchangerEffectiveAirVolumeRatio": None,
                            "AirHeatExchangerControl":
                                check_value(_norm(dataAC4[17], "ac_ahu_heat_exchanger_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑱自動換気切替機能の有無」", False, "無", "文字列", input_options["自動換気切替機能の有無"], None, None),
                            "AirHeatExchangerPowerConsumption":
                                check_value(dataAC4[18], "様式2-7.空調機 "+ str(i+1) +"行目:「⑲ローター消費電力」", False, None, "数値", None, 0, None),
                            "Info":
                                check_value(dataAC4[22], "様式2-7.空調機 "+ str(i+1) +"行目:「㉔備考」", False, None, "文字列", None, None, None),
                            "isAirHeatExchanger": check_value(_norm(dataAC4[14], "ac_ahu_heat_exchanger"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑮全熱交換器の有無」", False, "無", "文字列", input_options["全熱交換器の種別"], None, None),
                            "AirHeatExchanger_name": None,
                        }
                    )

                # 外気冷房制御のチェック（継続行に書いていれば有効にする）
                isEconomizer           = check_value(_norm(dataAC4[13], "ac_ahu_outdoor_cooling"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑭外気冷房の有無」", False, "無", "文字列", input_options["外気冷房の有無"], None, None)
                EconomizerMaxAirVolume = check_value(dataAC4[5],  "様式2-7.空調機 "+ str(i+1) +"行目:「⑥設計最大外気風量」", False, 0, "数値", None, None, None)

                if isEconomizer == "有" and EconomizerMaxAirVolume != "":
                    data["AirHandlingSystem"][unitKey]["isEconomizer"] = isEconomizer
                    data["AirHandlingSystem"][unitKey]["EconomizerMaxAirVolume"] = EconomizerMaxAirVolume

                # 予熱時外気取り入れ停止の有無
                isOutdoorAirCut = check_value(_norm(dataAC4[12], "ac_ahu_outdoor_intake_control"), "様式2-7.空調機 "+ str(i+1) +"行目:「⑬予熱時外気取り入れ停止の有無」", False, "無", "文字列", input_options["外気取入制御の有無"], None, None)
                if isOutdoorAirCut == "有":
                    data["AirHandlingSystem"][unitKey]["isOutdoorAirCut"] = isOutdoorAirCut

    # # 「基準設定仕様」の展開時に必要となる情報を記録：
    # 様式2-7で指定された熱源群・二次ポンプ群は、空調機群ごと・冷暖別に記録する。
    for ahu_name, ahu in data["AirHandlingSystem"].items():
        for field, equipment, mode in (
            ("HeatSource_cooling", "熱源群", "冷房"),
            ("HeatSource_heating", "熱源群", "暖房"),
            ("Pump_cooling", "二次ポンプ群", "冷房"),
            ("Pump_heating", "二次ポンプ群", "暖房"),
        ):
            if ahu[field] == REFERENCE_MARKER:
                reference_requests.append({
                    "equipment": equipment, "ahu": ahu_name, "mode": mode,
                    "source": f"{sheet_AC4.name} {ahu_source_rows.get(ahu_name, '?')}行目（{field}）",
                })

    ## Varidation
    for zone_name in data["AirConditioningZone"]:

        unit_name = data["AirConditioningZone"][zone_name]["AHU_cooling_insideLoad"]
        if unit_name != REFERENCE_MARKER and unit_name not in data["AirHandlingSystem"]:
            validation["error"].append( "様式2-1.空調ゾーン:「③空調機群名称（室負荷処理）」が 様式2-7.空調機群入力シートで定義されてません（ ゾーン "+ zone_name +"「"+ unit_name +"」）。") 

        unit_name = data["AirConditioningZone"][zone_name]["AHU_cooling_outdoorLoad"]
        if unit_name != REFERENCE_MARKER and unit_name not in data["AirHandlingSystem"]:
            validation["error"].append( "様式2-1.空調ゾーン:「④空調機群名称（外気負荷処理）」が 様式2-7.空調機群入力シートで定義されてません（ ゾーン "+ zone_name +"「"+ unit_name +"」）。") 

    #----------------------------------
    # 冷暖同時供給の有無の判定（冷房暖房ともに「有」であれば「有」とする）
    #----------------------------------
    for zone_name in data["AirConditioningZone"]:

        # 接続している空調機群 （様式2-1）
        AHU_c_insideload  = data["AirConditioningZone"][zone_name]["AHU_cooling_insideLoad"]
        AHU_c_outdoorload = data["AirConditioningZone"][zone_name]["AHU_cooling_outdoorLoad"]
        AHU_h_insideload  = data["AirConditioningZone"][zone_name]["AHU_heating_insideLoad"]
        AHU_h_outdoorload = data["AirConditioningZone"][zone_name]["AHU_heating_outdoorLoad"]

        # 空調機群が設定されていることを確認
        if (AHU_c_insideload in data["AirHandlingSystem"]) and (AHU_c_outdoorload in data["AirHandlingSystem"]) \
            and (AHU_h_insideload in data["AirHandlingSystem"]) and (AHU_h_outdoorload in data["AirHandlingSystem"]):

            # 熱源機群名称（冷房）
            iREF_c_i = data["AirHandlingSystem"][AHU_c_insideload]["HeatSource_cooling"]
            iREF_c_o = data["AirHandlingSystem"][AHU_c_outdoorload]["HeatSource_cooling"]

            # 熱源機群名称（暖房）
            iREF_h_i = data["AirHandlingSystem"][AHU_h_insideload]["HeatSource_heating"]
            iREF_h_o = data["AirHandlingSystem"][AHU_h_outdoorload]["HeatSource_heating"]

            # 熱源群が設定されていることを確認。
            if (iREF_c_i in data["HeatsourceSystem"]) and (iREF_c_o in data["HeatsourceSystem"]) \
                and (iREF_h_i in data["HeatsourceSystem"]) and (iREF_h_o in data["HeatsourceSystem"]):

                if "冷房" in data["HeatsourceSystem"][iREF_c_i] and "冷房" in data["HeatsourceSystem"][iREF_c_o] \
                    and "暖房" in data["HeatsourceSystem"][iREF_h_i] and "暖房" in data["HeatsourceSystem"][iREF_h_o]:

                    # 両方とも冷暖同時供給有無が「有」であったら
                    if data["HeatsourceSystem"][iREF_c_i]["冷房"]["isSimultaneous_for_ver2"] == "有" and \
                        data["HeatsourceSystem"][iREF_c_o]["冷房"]["isSimultaneous_for_ver2"] == "有" and \
                        data["HeatsourceSystem"][iREF_h_i]["暖房"]["isSimultaneous_for_ver2"] == "有" and \
                        data["HeatsourceSystem"][iREF_h_o]["暖房"]["isSimultaneous_for_ver2"] == "有":

                        data["AirConditioningZone"][zone_name]["isSimultaneousSupply"] = "有"

                    # 外調系統だけ冷暖同時であれば（暫定措置）
                    elif data["HeatsourceSystem"][iREF_c_i]["冷房"]["isSimultaneous_for_ver2"] == "無" and \
                        data["HeatsourceSystem"][iREF_c_o]["冷房"]["isSimultaneous_for_ver2"] == "有" and \
                        data["HeatsourceSystem"][iREF_h_i]["暖房"]["isSimultaneous_for_ver2"] == "無" and \
                        data["HeatsourceSystem"][iREF_h_o]["暖房"]["isSimultaneous_for_ver2"] == "有":

                        data["AirConditioningZone"][zone_name]["isSimultaneousSupply"] = "有（外気負荷）"

                    # 室負荷系統だけ冷暖同時であれば（暫定措置）
                    elif data["HeatsourceSystem"][iREF_c_i]["冷房"]["isSimultaneous_for_ver2"] == "有" and \
                        data["HeatsourceSystem"][iREF_c_o]["冷房"]["isSimultaneous_for_ver2"] == "無" and \
                        data["HeatsourceSystem"][iREF_h_i]["暖房"]["isSimultaneous_for_ver2"] == "有" and \
                        data["HeatsourceSystem"][iREF_h_o]["暖房"]["isSimultaneous_for_ver2"] == "無":

                        data["AirConditioningZone"][zone_name]["isSimultaneousSupply"] = "有（室負荷）"

    # isSimultaneous_for_ver2 要素を削除
    for iREF in data["HeatsourceSystem"]:
        if "冷房" in data["HeatsourceSystem"][iREF]:
            del data["HeatsourceSystem"][iREF]["冷房"]["isSimultaneous_for_ver2"]
        if "暖房" in data["HeatsourceSystem"][iREF]:
            del data["HeatsourceSystem"][iREF]["暖房"]["isSimultaneous_for_ver2"]

    #----------------------------------
    # 様式3-1 換気対象室入力シート の読み込み
    #----------------------------------
    ventilation_ref_sources = {}
    sheet_V1 = _find_form_sheet(wb, "F3-1")
    if sheet_V1 is not None and sheet_V1.nrows > 10:
        # Ver.3.11ではF列に設定欄が入り、換気種類と備考はH・I列に移った。
        has_reference_column = _is_sheet_header(sheet_V1.cell_value(5, 5), "基準設定仕様の設定")
        type_column = 7 if has_reference_column else 5
        info_column = 8 if has_reference_column else 7
        name_label = "⑦名称" if has_reference_column else "③換気機器名称"
        type_label = "⑧種類" if has_reference_column else "②換気種類"
        info_label = "⑨備考" if has_reference_column else "④備考"
        roomKey = None
        reference_settings_by_room = {}

        for i in range(10, sheet_V1.nrows):
            dataV = sheet_V1.row_values(i)
            if sheet_V1.cell_type(i, 1) == xlrd.XL_CELL_NUMBER:
                dataV[1] = str(int(dataV[1]))

            floor, room_name = dataV[:2]
            unit_name = dataV[6]
            starts_room = floor != "" and room_name != ""
            if starts_room:
                roomKey = f"{floor}_{room_name}"
                if roomKey not in data["Rooms"]:
                    validation["error"].append(
                        f"様式3-1.換気対象室:「①換気対象室」が 様式1.室仕様入力シートで定義されてません（{i + 1}行目「{roomKey}」）。"
                    )
                    continue
            elif floor != "" or room_name != "" or roomKey not in data["VentilationRoom"]:
                # 機器の追加行は直前の対象室を引き継ぐ。
                continue

            reference_setting = dataV[5] if has_reference_column else ""
            if reference_setting in ("設定する", "設定しない"):
                first_setting, first_row = reference_settings_by_room.setdefault(
                    roomKey, (reference_setting, i + 1)
                )
                if reference_setting != first_setting:
                    validation["error"].append(
                        f"様式3-1.換気対象室の「{roomKey}」で「基準設定仕様の設定」が混在しています"
                        f"（{first_row}行目「{first_setting}」、{i + 1}行目「{reference_setting}」）。"
                    )
                    continue

            if starts_room:
                if roomKey in data["VentilationRoom"]:
                    validation["error"].append(
                        f"様式3-1.換気対象室:「①換気対象室」に重複があります（{i + 1}行目「{roomKey}」）。"
                    )
                    continue
                data["VentilationRoom"][roomKey] = {"VentilationType": None, "VentilationUnitRef": {}}
            elif unit_name == "":
                continue

            row_label = f"様式3-1.換気対象室 {i + 1}行目"
            if reference_setting not in ("", "設定する", "設定しない"):
                validation["error"].append(f"{row_label}:「⑥基準設定仕様の設定」の入力が不正です。")
            use_reference_setting = reference_setting == "設定する"
            is_reference = use_reference_setting or (not has_reference_column and unit_name == REFERENCE_MARKER)
            unit_refs = data["VentilationRoom"][roomKey]["VentilationUnitRef"]
            if not is_reference:
                unit_name = check_value(unit_name, f"{row_label}:「{name_label}」", True, None, "文字列")
                if _duplicate_definition(
                    ventilation_ref_sources, (roomKey, unit_name), f"{sheet_V1.name} {i+1}行目",
                    f"換気対象室「{roomKey}」の{name_label}「{unit_name}」",
                ):
                    continue

            unit_type = _norm(dataV[type_column], "vt_fan_type")
            if is_reference and unit_type == "":
                # 種類が空欄の基準設定仕様は仮想の排気送風機として登録する。
                unit_type = "排気"
            unit_type = check_value(
                unit_type, f"{row_label}:「{type_label}」", True, None,
                "文字列", input_options["換気送風機の種類"],
            )
            info = check_value(dataV[info_column], f"{row_label}:「{info_label}」", None, None, "文字列")
            if is_reference:
                source_field = "基準設定仕様の設定" if use_reference_setting else "換気機器名称"
                reference_requests.append({
                    "equipment": "換気", "room": roomKey, "unitType": unit_type, "info": info,
                    "source": f"{sheet_V1.name} {i + 1}行目（{source_field}）",
                })
            else:
                unit_refs[unit_name] = {"UnitType": unit_type, "Info": info}

    #----------------------------------
    # 様式3-2 換気送風機入力シート の読み込み
    #----------------------------------
    # 様式3-2と3-3は換気機器名称を共有する。自動採番する付属送風機も対象。
    ventilation_sources = {}
    sheet_V2 = _find_form_sheet(wb, "F3-2")
    if sheet_V2 is not None:
        
        # 初期化
        unitKey = None

        # 行のループ
        for i in range(10,sheet_V2.nrows):

            # シートから「行」の読み込み
            dataV = sheet_V2.row_values(i)

            # 換気機器名称が空欄でない場合
            if (dataV[0] != ""):

                unitKey = str(dataV[0])

                if not _duplicate_definition(
                    ventilation_sources, unitKey, f"{sheet_V2.name} {i+1}行目", f"換気機器名称「{unitKey}」"
                ):
                    data["VentilationUnit"][unitKey] = {
                        "Number": 1,
                        "FanAirVolume":
                            check_value(dataV[1], "様式3-2.換気送風機 "+ str(i+1) +"行目:「②設計風量」", True, None, "数値", None, 0, None),
                        "MoterRatedPower":
                            check_value(dataV[2], "様式3-2.換気送風機 "+ str(i+1) +"行目:「③電動機定格出力」", True, None, "数値", None, 0, None),
                        "PowerConsumption": None,
                        "HighEfficiencyMotor":
                            check_value(_norm(dataV[3], "vt_control_high_efficiency_motor"), "様式3-2.換気送風機 "+ str(i+1) +"行目:「④高効率電動機の有無」", False, "無", "文字列", input_options["高効率電動機"], None, None),                        
                        "Inverter":
                            check_value(_norm(dataV[4], "vt_control_inverter"), "様式3-2.換気送風機 "+ str(i+1) +"行目:「⑤インバータの有無」", False, "無", "文字列", input_options["インバーター制御"], None, None),
                        "AirVolumeControl":
                            check_value(_norm(dataV[5], "vt_control_air_volume"), "様式3-2.換気送風機 "+ str(i+1) +"行目:「⑥送風量制御」", False, "無", "文字列", input_options["換気送風量制御"], None, None),
                        "VentilationRoomType": None,
                        "AC_CoolingCapacity": None,
                        "AC_RefEfficiency": None,
                        "AC_PumpPower": None,
                        "Info":
                            check_value(dataV[6], "様式3-2.換気送風機 "+ str(i+1) +"行目:「⑦備考」", False, "無", "文字列", None, None, None),
                    }

    #----------------------------------
    # 様式3-3 換気代替空調機入力シート の読み込み
    #----------------------------------
    sheet_V3 = _find_form_sheet(wb, "F3-3")
    if sheet_V3 is not None and sheet_V3.nrows > 10:
        has_fan_name_column = (
            _is_sheet_header(sheet_V3.cell_value(5, 5), "名称")
            and _is_sheet_header(sheet_V3.cell_value(5, 6), "種類")
        )
        
        # 初期化
        unitKey = None
        unitNum = 0
        skip_unit = False

        # 行のループ
        for i in range(10,sheet_V3.nrows):

            # シートから「行」の読み込み
            dataV = sheet_V3.row_values(i)
            if has_fan_name_column:
                # 任意の送風機名を除いて、共通の列順で読み取る。
                del dataV[5]

            # 換気機器名称が空欄でない場合 unitKey と unitNum をリセット
            if (dataV[0] != ""):

                unitKey = check_value(dataV[0], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「①換気機器名称」", True, None, "文字列", None, None, None)
                unitNum = 0
                skip_unit = _duplicate_definition(
                    ventilation_sources, unitKey, f"{sheet_V3.name} {i+1}行目", f"換気機器名称「{unitKey}」"
                )

            if skip_unit:
                continue
            if unitKey is None and dataV[5] != "":
                validation["error"].append(f"{sheet_V3.name} {i+1}行目: 換気機器名称を入力してください。")
                continue

            # 送風機の種類
            if (dataV[5] != ""):

                ventilation_type = check_value(_norm(dataV[5], "vt_fan_type"), "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑤送風機の種類」", True, None, "文字列", input_options["換気送風機の種類"], None, None)

                if ventilation_type == "空調":
                    if unitKey in data["VentilationUnit"]:
                        skip_unit = _duplicate_definition(
                            ventilation_sources, unitKey, f"{sheet_V3.name} {i+1}行目", f"換気機器名称「{unitKey}」"
                        )
                        continue

                    data["VentilationUnit"][unitKey] = {
                        "Number": 1,
                        "FanAirVolume":
                            check_value(dataV[6], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑦設計風量」", True, None, "数値", None, 0, None),
                        "MoterRatedPower":
                            check_value(dataV[7], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑧電動機定格出力」", True, None, "数値", None, 0, None),
                        "PowerConsumption": None,
                        "HighEfficiencyMotor":
                            check_value(_norm(dataV[8], "vt_control_high_efficiency_motor"), "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑨高効率電動機の有無」", False, "無", "文字列", input_options["高効率電動機"], None, None),
                        "Inverter":
                            check_value(_norm(dataV[9], "vt_control_inverter"), "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑩インバータの有無」", False, "無", "文字列", input_options["インバーター制御"], None, None),
                        "AirVolumeControl":
                            check_value(_norm(dataV[10], "vt_control_air_volume"), "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑪送風量制御」", False, "無", "文字列", input_options["換気送風量制御"], None, None),
                        "VentilationRoomType":
                            check_value(_norm(dataV[1], "vt_pac_room_usage"), "様式3-3.換気代替空調 "+ str(i+1) +"行目:「②換気対象室の用途」", True, None, "文字列か数値", input_options["換気代替空調対象室の用途"], None, None),
                        "AC_CoolingCapacity":
                            check_value(dataV[2], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「③必要冷却能力」", True, None, "数値", None, 0, None),
                        "AC_RefEfficiency":
                            check_value(dataV[3], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「④熱源効率」", True, None, "数値", None, 0, None),
                        "AC_PumpPower":
                            check_value(dataV[4], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑤ポンプ定格出力」", False, 0, "数値", None, -0.01, None),
                        "Info":
                            check_value(dataV[11], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑫備考」", False, "無", "文字列", None, None, None),
                    }
                
                elif ventilation_type in input_options["換気送風機の種類"]:

                    unitNum += 1

                    fan_key = f"{unitKey}_fan{unitNum}"
                    if _duplicate_definition(
                        ventilation_sources, fan_key, f"{sheet_V3.name} {i+1}行目", f"付属送風機名称「{fan_key}」"
                    ):
                        continue

                    data["VentilationUnit"][fan_key] = {
                        "Number": 1,
                        "FanAirVolume":
                            check_value(dataV[6], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑦設計風量」", True, None, "数値", None, 0, None),
                        "MoterRatedPower":
                            check_value(dataV[7], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑧電動機定格出力」", True, None, "数値", None, 0, None),
                        "PowerConsumption": None,
                        "HighEfficiencyMotor":
                            check_value(_norm(dataV[8], "vt_control_high_efficiency_motor"), "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑨高効率電動機の有無」", False, "無", "文字列", input_options["高効率電動機"], None, None),
                        "Inverter":
                            check_value(_norm(dataV[9], "vt_control_inverter"), "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑩インバータの有無」", False, "無", "文字列", input_options["インバーター制御"], None, None),
                        "AirVolumeControl":
                            check_value(_norm(dataV[10], "vt_control_air_volume"), "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑪送風量制御」", False, "無", "文字列", input_options["換気送風量制御"], None, None),
                        "VentilationRoomType": None,
                        "AC_CoolingCapacity": None,
                        "AC_RefEfficiency": None,
                        "AC_PumpPower": None,
                        "Info":
                            check_value(dataV[11], "様式3-3.換気代替空調 "+ str(i+1) +"行目:「⑫備考」", False, "無", "文字列", None, None, None),
                    }

                    for room_name, room in data["VentilationRoom"].items():
                        refs = room["VentilationUnitRef"]
                        if unitKey not in refs:
                            continue
                        if _duplicate_definition(
                            ventilation_ref_sources, (room_name, fan_key), f"{sheet_V3.name} {i+1}行目",
                            f"換気対象室「{room_name}」の付属送風機名称「{fan_key}」",
                        ):
                            continue
                        refs[fan_key] = {"UnitType": ventilation_type, "Info": ""}

    ## Varidation（換気）
    for room_name in data["VentilationRoom"]:
        for unit_name in data["VentilationRoom"][room_name]["VentilationUnitRef"]:
            if (unit_name != "") and (unit_name not in data["VentilationUnit"]):
                validation["error"].append( "様式3-1.換気対象室 ：換気対象室 "+ room_name +" の「③換気機器名称」で入力された機器 "+ unit_name +" は様式3-2、様式3-3で定義されていません。")

    #----------------------------------
    # 様式4 照明入力シート の読み込み
    #----------------------------------
    sheet_L = _find_form_sheet(wb, "F4")
    if sheet_L is not None:
        
        # 初期化
        roomKey = None

        light_num = 0

        # 行のループ
        for i in range(10,sheet_L.nrows):

            # シートから「行」の読み込み
            dataL = sheet_L.row_values(i)

            # 数値で入力された室名を文字列に変換
            if sheet_L.cell_type(i,1) == xlrd.XL_CELL_NUMBER:
                dataL[1] = str(int(sheet_L.cell_value(i,1)))

            # 階と室名が空欄でない場合
            if (dataL[0] != "") and (dataL[1] != ""):

                light_num = 0
                roomKey = str(dataL[0]) + '_' + str(dataL[1])

                if roomKey not in data["Rooms"]:

                    validation["error"].append( "様式4.照明:「①照明対象室」が 様式1.室仕様入力シートで定義されてません（"+ str(i+1) +"行目「"+ roomKey +"」）。") 

                elif roomKey in data["LightingSystems"]:

                    validation["error"].append( "様式4.照明:「①照明対象室」に重複があります（"+ str(i+1) +"行目「"+ roomKey +"」）。") 

                else:

                    data["LightingSystems"][roomKey] = {
                        "roomWidth": 
                            check_value(dataL[7], "様式4.照明 "+ str(i+1) +"行目:「②室の間口」", False, None, "数値", None, 0, None),
                        "roomDepth":
                            check_value(dataL[8], "様式4.照明 "+ str(i+1) +"行目:「③室の奥行」", False, None, "数値", None, 0, None),
                        "unitHeight":
                            check_value(dataL[6], "様式4.照明 "+ str(i+1) +"行目:「①天井高」", False, None, "数値", None, 0, None),
                        "roomIndex":
                            check_value(dataL[9], "様式4.照明 "+ str(i+1) +"行目:「④室指数」", False, None, "数値", None, 0, None),
                        "lightingUnit": {}
                    }

                    # 基準設定仕様を展開する際に必要となる情報を記録
                    if dataL[10] == REFERENCE_MARKER:
                        reference_requests.append({
                            "equipment": "照明", "room": roomKey,
                            "source": f"{sheet_L.name} {i+1}行目（機器名称）",
                        })
                        continue

                    unit_name = check_value(dataL[10], "様式4.照明 "+ str(i+1) +"行目:「④機器名称」", True, "器具A", "文字列", None, None, None)
                    data["LightingSystems"][roomKey]["lightingUnit"][unit_name] = {
                        "RatedPower":
                            check_value(dataL[11], "様式4.照明 "+ str(i+1) +"行目:「⑥定格消費電力」", True, None, "数値", None, 0, None),
                        "Number":
                            check_value(dataL[12], "様式4.照明 "+ str(i+1) +"行目:「⑦台数」", True, None, "数値", None, 0, None),
                        "OccupantSensingCTRL":
                            check_value(_norm(dataL[13], "lt_control_occupant_sensing"), "様式4.照明 "+ str(i+1) +"行目:「⑧在室検知制御」", False, "無", "文字列か数値", input_options["照明在室検知制御"], None, None),
                        "IlluminanceSensingCTRL":
                            check_value(_norm(dataL[14], "lt_control_illuminance_sensing"), "様式4.照明 "+ str(i+1) +"行目:「⑨明るさ検知制御」", False, "無", "文字列か数値", input_options["照明明るさ検知制御"], None, None),
                        "TimeScheduleCTRL":
                            check_value(_norm(dataL[15], "lt_control_time_schedule"), "様式4.照明 "+ str(i+1) +"行目:「⑩照明タイムスケジュール制御」", False, "無", "文字列か数値", input_options["照明タイムスケジュール制御"], None, None),
                        "InitialIlluminationCorrectionCTRL":
                            check_value(_norm(dataL[16], "lt_control_iumination_correction"), "様式4.照明 "+ str(i+1) +"行目:「⑪照明初期照度補正機能」", False, "無", "文字列か数値", input_options["照明初期照度補正機能"], None, None),
                    }

            # 階と室名が空欄の行は、直前の室に照明器具を追加する行。
            # 基準設定仕様なら消費電力が空欄でも自動生成できるので読み取る。
            elif (dataL[0] == "") and (dataL[1] == "") and (dataL[11] != "" or dataL[10] == REFERENCE_MARKER) and (roomKey in data["LightingSystems"]):

                light_num += 1

                # 追加行にも「基準設定仕様」を指定できる。面積はRoomsから取得する。
                if dataL[10] == REFERENCE_MARKER:
                    reference_requests.append({
                        "equipment": "照明", "room": roomKey,
                        "source": f"{sheet_L.name} {i+1}行目（機器名称）",
                    })
                    continue
                unit_name = check_value(dataL[10], "様式4.照明 "+ str(i+1) +"行目:「④機器名称」", True, "器具A"+str(light_num), "文字列", None, None, None)

                if unit_name in data["LightingSystems"][roomKey]["lightingUnit"]:

                    validation["error"].append( "様式4.照明:「⑤機器名称」に重複があります（"+ str(i+1) +"行目「"+ unit_name +"」）。")

                else:

                    data["LightingSystems"][roomKey]["lightingUnit"][unit_name] = {
                        "RatedPower":
                            check_value(dataL[11], "様式4.照明 "+ str(i+1) +"行目:「⑥定格消費電力」", True, None, "数値", None, 0, None),
                        "Number":
                            check_value(dataL[12], "様式4.照明 "+ str(i+1) +"行目:「⑦台数」", True, None, "数値", None, 0, None),
                        "OccupantSensingCTRL":
                            check_value(_norm(dataL[13], "lt_control_occupant_sensing"), "様式4.照明 "+ str(i+1) +"行目:「⑧在室検知制御」", False, "無", "文字列か数値", input_options["照明在室検知制御"], None, None),
                        "IlluminanceSensingCTRL":
                            check_value(_norm(dataL[14], "lt_control_illuminance_sensing"), "様式4.照明 "+ str(i+1) +"行目:「⑨明るさ検知制御」", False, "無", "文字列か数値", input_options["照明明るさ検知制御"], None, None),
                        "TimeScheduleCTRL":
                            check_value(_norm(dataL[15], "lt_control_time_schedule"), "様式4.照明 "+ str(i+1) +"行目:「⑩照明タイムスケジュール制御」", False, "無", "文字列か数値", input_options["照明タイムスケジュール制御"], None, None),
                        "InitialIlluminationCorrectionCTRL":
                            check_value(_norm(dataL[16], "lt_control_iumination_correction"), "様式4.照明 "+ str(i+1) +"行目:「⑪照明初期照度補正機能」", False, "無", "文字列か数値", input_options["照明初期照度補正機能"], None, None),
                    }

    #----------------------------------
    # 様式5-1 給湯対象室入力シート の読み込み
    #----------------------------------
    sheet_HW1 = _find_form_sheet(wb, "F5-1")
    if sheet_HW1 is not None:

        # 初期化
        roomKey = None

        # 行のループ
        for i in range(10,sheet_HW1.nrows):

            # シートから「行」の読み込み
            dataHW1 = sheet_HW1.row_values(i)

            # 数値で入力された室名を文字列に変換
            if sheet_HW1.cell_type(i,1) == xlrd.XL_CELL_NUMBER:
                dataHW1[1] = str(int(sheet_HW1.cell_value(i,1)))

            # 階と室名が空欄でない場合
            if (dataHW1[0] != "") and (dataHW1[1] != "") :

                # 階＋室をkeyとする
                roomKey = str(dataHW1[0]) + '_' + str(dataHW1[1])

                if roomKey not in data["Rooms"]:

                    validation["error"].append( "様式5-1.給湯対象室:「①給湯対象室」が 様式1.室仕様入力シートで定義されてません（"+ str(i+1) +"行目「"+ roomKey +"」）。") 

                elif roomKey in data["HotwaterRoom"]:

                    validation["error"].append( "様式5-1.給湯対象室:「①給湯対象室」に重複があります（"+ str(i+1) +"行目「"+ roomKey +"」）。") 

                else:

                    data["HotwaterRoom"][roomKey] = {
                        "HotwaterSystem":[
                            {
                                "UsageType": None,
                                "SystemName":
                                    check_value(dataHW1[7], "様式5-1.給湯対象室 "+ str(i+1) +"行目:「④給湯機器名称」", True, None, "文字列", None, None, None),
                                "HotWaterSavingSystem":
                                    check_value(_norm(dataHW1[6], "hw_water_saving_fixture"), "様式5-1.給湯対象室 "+ str(i+1) +"行目:「③節湯器具」", True, "無", "文字列", input_options["節湯器具"], None, None),
                                "Info":
                                    check_value(dataHW1[8], "様式5-1.給湯対象室 "+ str(i+1) +"行目:「⑤備考」", False, None, "文字列", None, 0, None),
                            }
                        ]
                    }

                    # 基準設定仕様を展開する際に必要となる情報を記録
                    if dataHW1[7] == REFERENCE_MARKER:
                        equipment_source_rows[("給湯", roomKey, 0)] = i + 1

            elif (dataHW1[6] != "" or dataHW1[7] == REFERENCE_MARKER) and (dataHW1[7] != "") and (roomKey in data["HotwaterRoom"]):

                data["HotwaterRoom"][roomKey]["HotwaterSystem"].append(
                    {
                        "UsageType": None,
                        "SystemName":
                            check_value(dataHW1[7], "様式5-1.給湯対象室 "+ str(i+1) +"行目:「④給湯機器名称」", True, None, "文字列", None, None, None),
                        "HotWaterSavingSystem":
                            check_value(_norm(dataHW1[6], "hw_water_saving_fixture"), "様式5-1.給湯対象室 "+ str(i+1) +"行目:「③節湯器具」", True, "無", "文字列", input_options["節湯器具"], None, None),
                        "Info":
                            check_value(dataHW1[8], "様式5-1.給湯対象室 "+ str(i+1) +"行目:「⑤備考」", False, None, "文字列", None, 0, None),
                    }
                )

                # 基準設定仕様を展開する際に必要となる情報を記録
                if dataHW1[7] == REFERENCE_MARKER:
                    system_index = len(data["HotwaterRoom"][roomKey]["HotwaterSystem"]) - 1
                    equipment_source_rows[("給湯", roomKey, system_index)] = i + 1

    # 様式5-1で読み取った「基準設定仕様」の位置を生成要求に記録する。
    for room_name, hotwater_room in data["HotwaterRoom"].items():
        for system_index, system in enumerate(hotwater_room["HotwaterSystem"]):
            if system["SystemName"] == REFERENCE_MARKER:
                reference_requests.append({
                    "equipment": "給湯", "room": room_name, "systemIndex": system_index,
                    "source": f"{sheet_HW1.name if sheet_HW1 is not None else '様式5-1.給湯対象室'} "
                              f"{equipment_source_rows.get(('給湯', room_name, system_index), '?')}行目（給湯機器名称）",
                })

    #----------------------------------
    # 様式5-2 給湯機器入力シート の読み込み
    #----------------------------------
    sheet_HW2 = _find_form_sheet(wb, "F5-2")
    if sheet_HW2 is not None:

        # 初期化
        unitKey = None

        # 行のループ
        for i in range(10,sheet_HW2.nrows):

            # シートから「行」の読み込み
            dataHW2 = sheet_HW2.row_values(i)

            # 給湯システム名称が空欄でない場合
            if (dataHW2[0] != ""):

                # 給湯システム名称をkeyとする
                unitKey = str(dataHW2[0])

                if unitKey in data["HotwaterSupplySystems"]:

                    validation["error"].append( "様式5-2.給湯機器:「①給湯機器名称」に重複があります（"+ str(i+1) +"行目「"+ unitKey +"」）。") 

                else:

                    # 燃料種別：i18n正規化 → エイリアス → 入力チェック
                    fuel_raw = _norm(str(dataHW2[1]), "hw_fuel_type")
                    fuel_raw, fuel_old = apply_type_alias(fuel_raw, _FUEL_TYPE_ALIASES)
                    if fuel_old:
                        validation["warning"].append(f"様式5-2.給湯機器 {i+1}行目: 燃料種別「{fuel_old}」を「{fuel_raw}」に置き換えました。")
                    fuel_type = check_value(fuel_raw, "様式5-2.給湯機器 "+ str(i+1) +"行目:「②燃料種類」", True, None, "文字列", input_options["燃料種別"], None, None)
                    HeatSourceType = _FUEL_TO_HEATSOURCE.get(fuel_type)

                    RatedCapacity = check_value(dataHW2[2], "様式5-2.給湯機器 "+ str(i+1) +"行目:「③定格加熱能力」", True, None, "数値", None, 0, None)
                    efficiency = check_value(dataHW2[3], "様式5-2.給湯機器 "+ str(i+1) +"行目:「④熱源効率」", True, None, "数値", None, 0, None)

                    if RatedCapacity == None or RatedCapacity == "":
                        RatedFuelConsumption = None
                    elif efficiency == None  or efficiency == "" or efficiency <= 0:
                        RatedFuelConsumption = None
                    else:
                        RatedFuelConsumption = RatedCapacity / efficiency

                    InsulationType = str(dataHW2[4]).replace("１","1")

                    data["HotwaterSupplySystems"][unitKey] = {
                        "HeatSourceUnit":[
                            {
                                "UsageType": "給湯負荷用",
                                "HeatSourceType": HeatSourceType,
                                "Number": 1,
                                "RatedCapacity": RatedCapacity,
                                "RatedPowerConsumption": 0,
                                "RatedFuelConsumption": RatedFuelConsumption,
                            }
                        ],
                        "InsulationType":
                            check_value(_norm(InsulationType, "hw_pipe_insulation_level"), "様式5-2.給湯機器 "+ str(i+1) +"行目:「⑤配管保温仕様」", True, None, "文字列", input_options["配管保温仕様"], None, None),
                        "PipeSize": 
                            check_value(dataHW2[5], "様式5-2.給湯機器 "+ str(i+1) +"行目:「⑥接続口径」", True, None, "数値", None, 0, None),
                        "SolarSystemArea":
                            check_value(dataHW2[6], "様式5-2.給湯機器 "+ str(i+1) +"行目:「⑦有効集熱面積」", False, None, "数値", None, 0, None),
                        "SolarSystemDirection":
                            check_value(dataHW2[7], "様式5-2.給湯機器 "+ str(i+1) +"行目:「⑧集熱面の方位角」", False, None, "数値", None, -360, 360),
                        "SolarSystemAngle": 
                            check_value(dataHW2[8], "様式5-2.給湯機器 "+ str(i+1) +"行目:「⑨集熱面の傾斜角」", False, None, "数値", None, -180, 180),
                        "Info":
                            check_value(dataHW2[9], "様式5-2.給湯機器 "+ str(i+1) +"行目:「⑩備考」", False, None, "文字列", None, 0, None),
                    }

    #----------------------------------
    # 様式6 昇降機入力シート の読み込み
    #----------------------------------
    sheet_EV = _find_form_sheet(wb, "F6")
    if sheet_EV is not None:

        def elevator_spec_value(value, *check_args):
            # 「基準設定仕様」の場合はチェックせずに None を返す
            if is_reference_elevator:
                return None
            return check_value(value, *check_args)

        # 初期化
        roomKey = None

        # 行のループ
        for i in range(10,sheet_EV.nrows):

            # シートから「行」の読み込み
            dataEV = sheet_EV.row_values(i)

            # 数値で入力された室名を文字列に変換
            if sheet_EV.cell_type(i,1) == xlrd.XL_CELL_NUMBER:
                dataEV[1] = str(int(sheet_EV.cell_value(i,1)))

            # 全角括弧と半角括弧の置換
            if str(dataEV[9]) == "VVVF（電力回生なし）":
                dataEV[9] = "VVVF(電力回生なし)"
            elif str(dataEV[9]) == "VVVF（電力回生あり）":
                dataEV[9] = "VVVF(電力回生あり)"
            elif str(dataEV[9]) == "VVVF（電力回生なし、ギアレス）":
                dataEV[9] = "VVVF(電力回生なし、ギアレス)"
            elif str(dataEV[9]) == "VVVF（電力回生あり、ギアレス）":
                dataEV[9] = "VVVF(電力回生あり、ギアレス)"

            is_reference_elevator = dataEV[4] == REFERENCE_MARKER
            
            # 階と室名が空欄でない場合
            if (dataEV[0] != "") and (dataEV[1] != "") :

                # 階＋室をkeyとする
                roomKey = str(dataEV[0]) + '_' + str(dataEV[1])

                if roomKey not in data["Rooms"]:

                    validation["error"].append( "様式6.昇降機:「①主要な対象室」が 様式1.室仕様入力シートで定義されてません（"+ str(i+1) +"行目「"+ roomKey +"」）。") 

                else:

                    if roomKey in data["Elevators"]:  # 昇降機については、室名の重複があり得る。

                        data["Elevators"][roomKey]["Elevator"].append(
                            {
                                "ElevatorName":
                                    check_value(dataEV[4], "様式6.昇降機 "+ str(i+1) +"行目:「②機器名称」", False, "-", "文字列", None, None, None),                            
                                "Number": 
                                    elevator_spec_value(dataEV[5], "様式6.昇降機 "+ str(i+1) +"行目:「③台数」", True, None, "数値", None, 0, None),
                                "LoadLimit":
                                    elevator_spec_value(dataEV[6], "様式6.昇降機 "+ str(i+1) +"行目:「④積載量」", True, None, "数値", None, 0, None),
                                "Velocity":
                                    elevator_spec_value(dataEV[7], "様式6.昇降機 "+ str(i+1) +"行目:「⑤速度」", True, None, "数値", None, 0, None),
                                "TransportCapacityFactor":
                                    elevator_spec_value(dataEV[8], "様式6.昇降機 "+ str(i+1) +"行目:「⑥輸送能力係数」", True, 1, "数値", None, 0, None),
                                "ControlType":
                                    elevator_spec_value(_norm(dataEV[9], "ev_control_type"), "様式6.昇降機 "+ str(i+1) +"行目:「⑦速度制御方式」", True, "交流帰還制御", "文字列", input_options["速度制御方式"], 0, None),
                                "Info":
                                    check_value(dataEV[10], "様式6.昇降機 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                            }
                        )

                        # 基準設定仕様を展開する際に必要となる情報を記録
                        if dataEV[4] == REFERENCE_MARKER:
                            elevator_index = len(data["Elevators"][roomKey]["Elevator"]) - 1
                            equipment_source_rows[("昇降機", roomKey, elevator_index)] = i + 1
                        
                    else:

                        data["Elevators"][roomKey] = {
                            "Elevator": [
                                {
                                    "ElevatorName":
                                        check_value(dataEV[4], "様式6.昇降機 "+ str(i+1) +"行目:「②機器名称」", False, "-", "文字列", None, None, None),                            
                                    "Number": 
                                        elevator_spec_value(dataEV[5], "様式6.昇降機 "+ str(i+1) +"行目:「③台数」", True, None, "数値", None, 0, None),
                                    "LoadLimit":
                                        elevator_spec_value(dataEV[6], "様式6.昇降機 "+ str(i+1) +"行目:「④積載量」", True, None, "数値", None, 0, None),
                                    "Velocity":
                                        elevator_spec_value(dataEV[7], "様式6.昇降機 "+ str(i+1) +"行目:「⑤速度」", True, None, "数値", None, 0, None),
                                    "TransportCapacityFactor":
                                        elevator_spec_value(dataEV[8], "様式6.昇降機 "+ str(i+1) +"行目:「⑥輸送能力係数」", True, 1, "数値", None, 0, None),
                                    "ControlType":
                                        elevator_spec_value(_norm(dataEV[9], "ev_control_type"), "様式6.昇降機 "+ str(i+1) +"行目:「⑦速度制御方式」", True, "交流帰還制御", "文字列", input_options["速度制御方式"], 0, None),
                                    "Info":
                                        check_value(dataEV[10], "様式6.昇降機 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                                }
                            ]
                        }

                        # 基準設定仕様を展開する際に必要となる情報を記録
                        if dataEV[4] == REFERENCE_MARKER:
                            equipment_source_rows[("昇降機", roomKey, 0)] = i + 1

            elif (dataEV[5] != "") and (roomKey in data["Elevators"]):

                data["Elevators"][roomKey]["Elevator"].append(
                    {
                        "ElevatorName":
                            check_value(dataEV[4], "様式6.昇降機 "+ str(i+1) +"行目:「②機器名称」", False, "-", "文字列", None, None, None),                            
                        "Number": 
                            elevator_spec_value(dataEV[5], "様式6.昇降機 "+ str(i+1) +"行目:「③台数」", True, None, "数値", None, 0, None),
                        "LoadLimit":
                            elevator_spec_value(dataEV[6], "様式6.昇降機 "+ str(i+1) +"行目:「④積載量」", True, None, "数値", None, 0, None),
                        "Velocity":
                            elevator_spec_value(dataEV[7], "様式6.昇降機 "+ str(i+1) +"行目:「⑤速度」", True, None, "数値", None, 0, None),
                        "TransportCapacityFactor":
                            elevator_spec_value(dataEV[8], "様式6.昇降機 "+ str(i+1) +"行目:「⑥輸送能力係数」", True, 1, "数値", None, 0, None),
                        "ControlType":
                            elevator_spec_value(_norm(dataEV[9], "ev_control_type"), "様式6.昇降機 "+ str(i+1) +"行目:「⑦速度制御方式」", True, "交流帰還制御", "文字列", input_options["速度制御方式"], 0, None),
                        "Info":
                            check_value(dataEV[10], "様式6.昇降機 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                    }
                )

                # 基準設定仕様を展開する際に必要となる情報を記録
                if dataEV[4] == REFERENCE_MARKER:
                    elevator_index = len(data["Elevators"][roomKey]["Elevator"]) - 1
                    equipment_source_rows[("昇降機", roomKey, elevator_index)] = i + 1

    # 様式6で読み取った「基準設定仕様」の位置を生成要求に記録する。
    for room_name, elevator_room in data["Elevators"].items():
        for elevator_index, elevator in enumerate(elevator_room["Elevator"]):
            if elevator["ElevatorName"] == REFERENCE_MARKER:
                reference_requests.append({
                    "equipment": "昇降機", "room": room_name, "elevatorIndex": elevator_index,
                    "source": f"{sheet_EV.name if sheet_EV is not None else '様式6.昇降機'} "
                              f"{equipment_source_rows.get(('昇降機', room_name, elevator_index), '?')}行目（機器名称）",
                })

    #----------------------------------
    # 様式7-1 太陽光発電入力シート の読み込み
    #----------------------------------
    sheet_PV = _find_form_sheet(wb, "F7-1")
    if sheet_PV is not None:

        # 初期化
        unitKey = None

        # 行のループ
        for i in range(10,sheet_PV.nrows):

            # シートから「行」の読み込み
            dataPV = sheet_PV.row_values(i)

            # 太陽光発電システム名称が空欄でない場合
            if (dataPV[0] != ""):

                if dataPV[0] in data["PhotovoltaicSystems"]:

                    validation["error"].append( "様式7-1.太陽光発電:「①太陽光発電システム名称」に重複があります（"+ str(i+1) +"行目「"+ str(dataPV[0]) +"」）。")

                else:

                    data["PhotovoltaicSystems"][dataPV[0]] = {

                        "PowerConditionerEfficiency":
                            check_value(dataPV[1], "様式7-1.太陽光発電 "+ str(i+1) +"行目:「②パワーコンディショナの効率」", False, 0.927, "数値", None, 0, 1),
                        "CellType":
                            check_value(_norm(dataPV[2], "pv_solar_cell_type"), "様式7-1.太陽光発電 "+ str(i+1) +"行目:「③太陽電池の種類」", True, None, "文字列", input_options["太陽電池の種類"], None, None),
                        "ArraySetupType":
                            check_value(_norm(dataPV[3], "pv_array_type"), "様式7-1.太陽光発電 "+ str(i+1) +"行目:「④アレイ設置方式」", True, None, "文字列", input_options["アレイ設置方式"], None, None),
                        "ArrayCapacity":
                            check_value(dataPV[4], "様式7-1.太陽光発電 "+ str(i+1) +"行目:「⑤アレイのシステム容量」", True, None, "数値", None, 0, None),
                        "Direction":
                            check_value(dataPV[5], "様式7-1.太陽光発電 "+ str(i+1) +"行目:「⑥パネルの方位角」", True, None, "数値", None, -360, 360),
                        "Angle":
                            check_value(dataPV[6], "様式7-1.太陽光発電 "+ str(i+1) +"行目:「⑦パネルの傾斜角」", True, None, "数値", None, -180, 180),
                        "Info": 
                            check_value(dataPV[1], "様式7-1.太陽光発電 "+ str(i+1) +"行目:「⑧備考」", False, None, "文字列", None, None, None),
                    
                    }
    
    #----------------------------------
    # 様式7-3 コジェネ入力シート の読み込み
    #----------------------------------
    sheet_CG = _find_form_sheet(wb, "F7-3")
    if sheet_CG is not None:

        # 初期化
        unitKey = None

        # 行のループ
        for i in range(10,sheet_CG.nrows):

            # シートから「行」の読み込み
            dataCG = sheet_CG.row_values(i)

            # コージェネレーション設備名称が空欄でない場合
            if (dataCG[0] != ""):

                # 重複チェック
                if dataCG[0] in data["CogenerationSystems"]:

                    validation["error"].append( "様式7-3.コジェネ:「①コージェネレーション設備名称」に重複があります（"+ str(i+1) +"行目「"+ str(dataCG[0]) +"」）。")

                else:

                    data["CogenerationSystems"][dataCG[0]] = {

                        "RatedCapacity":
                            check_value(dataCG[1], "様式7-3.コジェネ "+ str(i+1) +"行目:「②定格発電出力」", True, None, "数値", None, 0, None),
                        "Number":
                            check_value(dataCG[2], "様式7-3.コジェネ "+ str(i+1) +"行目:「③設置台数」", True, None, "数値", None, 0, None),
                        "PowerGenerationEfficiency_100":
                            check_value(dataCG[3], "様式7-3.コジェネ "+ str(i+1) +"行目:「④発電効率（負荷率1.00)」", True, None, "数値", None, 0, 1),
                        "PowerGenerationEfficiency_75":
                            check_value(dataCG[4], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑤発電効率（負荷率0.75)」", True, None, "数値", None, 0, 1),                    
                        "PowerGenerationEfficiency_50":
                            check_value(dataCG[5], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑥発電効率（負荷率0.50)」", True, None, "数値", None, 0, 1),       
                        "HeatGenerationEfficiency_100":
                            check_value(dataCG[6], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑦排熱効率（負荷率1.00)」", True, None, "数値", None, 0, 1),
                        "HeatGenerationEfficiency_75":
                            check_value(dataCG[7], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑧排熱効率（負荷率0.75)」", True, None, "数値", None, 0, 1),
                        "HeatGenerationEfficiency_50":
                            check_value(dataCG[8], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑨排熱効率（負荷率0.50)」", True, None, "数値", None, 0, 1),

                        "HeatRecoveryPriorityCooling":
                            check_value(_norm(dataCG[9], "cgs_heat_recovery_priority"), "様式7-3.コジェネ "+ str(i+1) +"行目:「⑩排熱利用優先順位（空調冷熱源)」", False, None, "文字列", input_options["排熱利用優先順位"], None, None),
                        "HeatRecoveryPriorityHeating":
                            check_value(_norm(dataCG[10], "cgs_heat_recovery_priority"), "様式7-3.コジェネ "+ str(i+1) +"行目:「⑪排熱利用優先順位（空調温熱源)」", False, None, "文字列", input_options["排熱利用優先順位"], None, None),
                        "HeatRecoveryPriorityHotWater":
                            check_value(_norm(dataCG[11], "cgs_heat_recovery_priority"), "様式7-3.コジェネ "+ str(i+1) +"行目:「⑫排熱利用優先順位（給湯)」", False, None, "文字列", input_options["排熱利用優先順位"], None, None),
                        "24hourOperation":
                            check_value(_norm(dataCG[12], "cgs_24hours_operation"), "様式7-3.コジェネ "+ str(i+1) +"行目:「⑬24時間運転の有無」", False, "無", "文字列", input_options["24時間運転の有無"], None, None),
                        
                        "CoolingSystem":
                            check_value(dataCG[13], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑭排熱利用系統（空調冷熱源)」", False, None, "文字列", data["HeatsourceSystem"], None, None),
                        "HeatingSystem":
                            check_value(dataCG[14], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑮排熱利用系統（空調温熱源)」", False, None, "文字列", data["HeatsourceSystem"], None, None),
                        "HowWaterSystem":
                            check_value(dataCG[15], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑯排熱利用系統（給湯)」", False, None, "文字列", data["HotwaterSupplySystems"], None, None),
                        "Info":
                            check_value(dataCG[16], "様式7-3.コジェネ "+ str(i+1) +"行目:「⑰備考」", False, None, "文字列", None, None, None),

                    }

        ## Varidation
        for csg_system in data["CogenerationSystems"]:

            # 重複をチェックする。ただし、空欄の重複は許可する。
            if check_duplicates(list(filter(
                lambda x : x != None and x != "", [
                    data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityCooling"],
                    data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityHeating"],
                    data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityHotWater"]
                ]))):

                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用優先順位に重複があります。")

            if data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityCooling"] == "" and \
                data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityHeating"] == "" and \
                data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityHotWater"] == "":

                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用優先順位が入力されていません。")

            if data["CogenerationSystems"][csg_system]["CoolingSystem"] == "" and \
                data["CogenerationSystems"][csg_system]["HeatingSystem"] == "" and \
                data["CogenerationSystems"][csg_system]["HowWaterSystem"] == "":

                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用系統が入力されていません。")

            if (data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityCooling"] != "" and data["CogenerationSystems"][csg_system]["CoolingSystem"] == ""):
                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用系統（冷熱源）が入力されていません。")

            if (data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityCooling"] == "" and data["CogenerationSystems"][csg_system]["CoolingSystem"] != ""):
                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用優先順位（冷熱源）が入力されていません。")

            if (data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityHeating"] != "" and data["CogenerationSystems"][csg_system]["HeatingSystem"] == ""):
                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用系統（温熱源）が入力されていません。")

            if (data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityHeating"] == "" and data["CogenerationSystems"][csg_system]["HeatingSystem"] != ""):
                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用優先順位（温熱源）が入力されていません。")

            if (data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityHotWater"] != "" and data["CogenerationSystems"][csg_system]["HowWaterSystem"] == ""):
                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用系統（給湯）が入力されていません。")

            if (data["CogenerationSystems"][csg_system]["HeatRecoveryPriorityHotWater"] == "" and data["CogenerationSystems"][csg_system]["HowWaterSystem"] != ""):
                validation["error"].append( "様式7-3.コジェネ: コージェネレーション設備名称「"+ csg_system +"」の排熱利用優先順位（給湯）が入力されていません。")


    #----------------------------------
    # 様式SP-AC-CW 熱源冷却水温度（日別）入力シート の読み込み
    #----------------------------------
    sheet_SP_AC_CW = _find_sp_sheet(wb, "SP-AC-CW")
    if data["CalculationMode"]["SP-AC-CW 熱源冷却水温度（日別）入力シート"] and sheet_SP_AC_CW is not None:

        try:

            data["SpecialInputData"]["heatsource_chilled_water_temp"] = {}

            ref_column_num = _named_columns(
                sheet_SP_AC_CW, 7, "熱源群名称", "Heat Source Group Name"
            )

            # データの読み込み
            for ref_name in ref_column_num:
                dataSP_AC_CW = []
                for i in range(10,365+10):
                    dataSP_AC_CW.append( sheet_SP_AC_CW.cell_value(i, ref_column_num[ref_name]) ) 
                data["SpecialInputData"]["heatsource_chilled_water_temp"][ref_name] = dataSP_AC_CW

        except Exception as e:
            validation["error"].append( "様式SP-AC-CW) 熱源冷却水温度: シートの読み込みに失敗しました。"+ str(e) +"。")


    #----------------------------------
    # 様式 SP-AC-WT 熱源送水温度入力シート の読み込み
    #----------------------------------
    sheet_SP_AC_WT = _find_sp_sheet(wb, "SP-AC-WT")
    if data["CalculationMode"]["SP-AC-WT 熱源送水温度（日別）入力シート"] and sheet_SP_AC_WT is not None:

        try:

            data["SpecialInputData"]["heatsource_supply_water_temp"] = {}

            ref_column_num = _named_columns(
                sheet_SP_AC_WT, 7, "熱源群名称", "Heat Source Group Name"
            )

            # データの読み込み
            for ref_name in ref_column_num:
                dataSP_AC_WT = []
                for i in range(10,365+10):
                    dataSP_AC_WT.append( sheet_SP_AC_WT.cell_value(i, ref_column_num[ref_name]) ) 
                data["SpecialInputData"]["heatsource_supply_water_temp"][ref_name] = dataSP_AC_WT

        except Exception as e:
            validation["error"].append( "様式SP-AC-WT) 熱源送水温度（日別）入力シート: シートの読み込みに失敗しました。"+ str(e) +"。")


    #----------------------------------
    # 様式 SP-AC-AL 空調負荷（時刻別）入力シート の読み込み
    #----------------------------------
    sheet_SP_AC_AL = _find_sp_sheet(wb, "SP-AC-AL")
    if data["CalculationMode"]["SP-AC-AL 空調負荷（時刻別）入力シート"] and sheet_SP_AC_AL is not None:

        try:

            data["SpecialInputData"]["Qahu"] = {}

            ahu_column_num = _named_columns(
                sheet_SP_AC_AL, 4, "空調機群名称", "Air-Conditioning Unit Group Name"
            )

            # データの読み込み
            for ahu_name in ahu_column_num:
                dataSP_AC_AL = []
                for i in range(10,8760+10):
                    dataSP_AC_AL.append( sheet_SP_AC_AL.cell_value(i, ahu_column_num[ahu_name]) ) 
                data["SpecialInputData"]["Qahu"][ahu_name] = bc.trans_8760to36524(dataSP_AC_AL)

        except Exception as e:
            validation["error"].append( "様式SP-AC-AL) 空調負荷（時刻別）入力シート: シートの読み込みに失敗しました。"+ str(e) +"。")


    #----------------------------------
    # 様式 SP-AC-OA 外気エンタルピー補正値入力シート の読み込み
    #----------------------------------
    sheet_SP_AC_OA = _find_sp_sheet(wb, "SP-AC-OA")
    if data["CalculationMode"]["SP-AC-OA: 外気エンタルピー補正値入力シート"] and sheet_SP_AC_OA is not None:

        try:

            data["SpecialInputData"]["HoaDaily_delta"] = {}

            ahu_column_num = _named_columns(
                sheet_SP_AC_OA, 7, "空調機群名称", "Air-Conditioning Unit Group Name"
            )

            # データの読み込み
            for ahu_name in ahu_column_num:
                dataSP_AC_OA = []
                for i in range(10,365+10):
                    dataSP_AC_OA.append( sheet_SP_AC_OA.cell_value(i, ahu_column_num[ahu_name]) ) 
                data["SpecialInputData"]["HoaDaily_delta"][ahu_name] = dataSP_AC_OA

        except Exception as e:
            validation["error"].append( "様式SP-AC-OA) 外気エンタルピー補正値入力シート: シートの読み込みに失敗しました。"+ str(e) +"。")


    #----------------------------------
    # 様式SP-AC-RL 室負荷（日別）入力シート の読み込み
    #----------------------------------
    sheet_SP_AC_RL = _find_sp_sheet(wb, "SP-AC-RL")
    if data["CalculationMode"]["SP-AC-RL 室負荷（日別）入力シート"] and sheet_SP_AC_RL is not None:

        try:

            data["SpecialInputData"]["Qroom"] = {}

            # 階・空調ゾーン名称・室負荷の種類を検索
            floor_list = sheet_SP_AC_RL.row_values(7)
            room_list  = sheet_SP_AC_RL.row_values(8)
            type_list  = sheet_SP_AC_RL.row_values(9)

            # 入力されている列について、室名称と列数の対応関係を保存
            room_column_num = {}
            load_sources = {}
            for column_num in range(len(room_list)):

                if (
                    floor_list[column_num] != ""
                    and room_list[column_num] != ""
                    and type_list[column_num] != ""
                    and not _is_sheet_header(floor_list[column_num], "階", "Floor")
                    and not _is_sheet_header(
                        room_list[column_num],
                        "空調ゾーン名称",
                        "Air-Conditioning Zone Name",
                    )
                    and not _is_sheet_header(
                        type_list[column_num],
                        "室負荷の種類",
                        "Room Load Type",
                    )
                ):
                    
                    # 階と室名をkeyとする
                    roomKey = str(floor_list[column_num]) + '_' + str(room_list[column_num])

                    load_type = type_list[column_num]
                    column = xlrd.formula.colname(column_num)
                    if _duplicate_definition(
                        load_sources, (roomKey, load_type), f"{sheet_SP_AC_RL.name} {column}8:{column}10",
                        f"空調ゾーン「{roomKey}」と室負荷の種類「{load_type}」の組み合わせ",
                    ):
                        continue
                    room_column_num.setdefault(roomKey, {})[load_type] = column_num

            for roomKey in room_column_num:
                for load_type in room_column_num[roomKey]:

                    dataSP_AC_RL = []
                    for i in range(10,365+10):
                        dataSP_AC_RL.append( sheet_SP_AC_RL.cell_value(i, room_column_num[roomKey][load_type])) 

                    if roomKey in data["SpecialInputData"]["Qroom"]:
                        data["SpecialInputData"]["Qroom"][roomKey][load_type] = dataSP_AC_RL
                    else:
                        data["SpecialInputData"]["Qroom"][roomKey] = {}
                        data["SpecialInputData"]["Qroom"][roomKey][load_type] = dataSP_AC_RL

        except Exception as e:
            validation["error"].append( "様式SP-AC-RL) 室負荷（日別）入力シート: シートの読み込みに失敗しました。"+ str(e) +"。")


    #----------------------------------
    # 様式SP-AC-ST 日射熱取得率（日別）入力シート の読み込み
    #----------------------------------
    sheet_SP_AC_ST = _find_sp_sheet(wb, "SP-AC-ST")
    if data["CalculationMode"]["SP-AC-ST 日射熱取得率（日別）入力シート"] and sheet_SP_AC_ST is not None:

        try:

            data["SpecialInputData"]["window_Ivalue"] = {}

            window_column_num = _named_columns(
                sheet_SP_AC_ST, 4, "開口部名称", "Opening Name"
            )

            # データの読み込み
            for window_name in window_column_num:
                dataSP_AC_ST = []
                for i in range(10,365+10):
                    dataSP_AC_ST.append( sheet_SP_AC_ST.cell_value(i, window_column_num[window_name]) ) 
                data["SpecialInputData"]["window_Ivalue"][window_name] = dataSP_AC_ST

        except Exception as e:
            validation["error"].append( "様式SP-AC-ST) 日射熱取得率（日別）入力シート: シートの読み込みに失敗しました。"+ str(e) +"。")


    # 所属条件の検証はJSON直接入力と共通。Excelでは行番号を付けて返す。
    validation["error"].extend(validate_air_conditioning_zones(data, zone_sources))

    # 全シートの生成要求を中間JSONに格納する。
    if reference_requests:
        data[REQUESTS_KEY] = reference_requests

    return data, validation


if __name__ == '__main__':

    print('----- make_inputdata.py -----')

    
    file_name = "./examples/sample01_WEBPRO_inputSheet_for_Ver3.8.xlsx"
    file_name = "./examples/sample01_WEBPRO_inputSheet_for_Ver3.8_English.xlsx"
    
    inputdata, validation = make_jsondata_from_Ver2_sheet(file_name)
    print(validation)

    # json出力
    # with open("./examples/sample01_WEBPRO_inputSheet_for_Ver3.8.json",'w', encoding='utf-8') as fw:
    #     json.dump(inputdata,fw,indent=4,ensure_ascii=False)

    with open("./input/④WEBPRO_inputSheet_for_Ver3.9_SPシート_外気エンタルピー補正.json",'w', encoding='utf-8') as fw:
        json.dump(inputdata,fw,indent=4,ensure_ascii=False)
