"""Excel読取時に、同じ登録先への上書きを防ぐ。"""

import json

import pytest
from openpyxl import Workbook

from builelib.input import parse_input_sheet
from builelib.input.make_inputdata import get_input_options, make_jsondata_from_Ver2_sheet
from builelib.runner import calculate


def _save(tmp_path, sheets):
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row, values in rows.items():
            for col, value in enumerate(values, 1):
                sheet.cell(row, col, value)
    path = tmp_path / "input.xlsx"
    book.save(path)
    return path


def _read(tmp_path, sheets):
    data, validation = make_jsondata_from_Ver2_sheet(str(_save(tmp_path, sheets)))
    return data, validation["error"]


def test_room_usage_duplicates_stop_calculation(tmp_path):
    bases = ["Patient room", "Examination room", "Office room", "Nursing staff room",
             "Waiting room", "Changing room or storage", "Laboratory", "Bathroom", "Machine room"]
    rows = {i: ["Hospital", "Hospital", base] for i, base in enumerate(bases, 11)}
    building = {
        1: ["F0"], 9: [None, None, "Hospital"], 10: [None, None, None, "東京都"],
        12: [None, None, "8"], 17: [None, None, 9600], 18: [None, None, "A5"],
        19: [None, None, 1.36], 20: [None, None, 1.36],
    }
    sheets = {"F0": building, "SP-RT-UC": rows}
    calculate(_save(tmp_path, sheets))

    def output(name):
        return json.loads((tmp_path / f"input_{name}.json").read_text(encoding="utf-8"))

    errors = output("validation")["error"]
    assert len(errors) == 8
    for row, error in enumerate(errors, 12):
        assert "SP-RT-UC" in error and "重複" in error
        assert f"{row}行目" in error and "11行目" in error and "Hospital" in error
    conditions = output("input")["SpecialInputData"]["room_usage_condition"]["病院等"]
    assert conditions["Hospital"]["ベースとする室用途"] == "病室"
    assert "実行されませんでした" in output("result_AC")["error"]
    for row in rows.values():
        row[1] = row[2]
    corrected = parse_input_sheet(_save(tmp_path, sheets))
    assert corrected.errors == []
    assert len(corrected.data["SpecialInputData"]["room_usage_condition"]["病院等"]) == 9


def test_room_usage_checks_normalized_pair_only(tmp_path):
    rows = {
        11: ["Hospital", "Machine room", "Machine room"],
        12: ["病院等", "機械室", "病室"],
        13: ["病院等", "特別室A", "病室"],
        14: ["病院等", "特別室B", "病室"],
        15: ["事務所等", "特別室A", "事務室"],
    }
    data, errors = _read(tmp_path, {"SP-RT-UC) 室使用条件": rows})
    assert len(errors) == 1 and "重複" in errors[0] and "機械室" in errors[0]
    conditions = data["SpecialInputData"]["room_usage_condition"]
    assert set(conditions["病院等"]) == {"機械室", "特別室A", "特別室B"}
    assert conditions["病院等"]["機械室"]["ベースとする室用途"] == "機械室"
    assert "特別室A" in conditions["事務所等"]
    assert "特別室A" not in get_input_options()["室用途"]["病院等"]
    del rows[12]
    assert _read(tmp_path, {"SP-RT-UC": rows})[1] == []


def test_row_definitions_keep_first_and_respect_disabled_sheets(tmp_path):
    sheets = {
        "SP-CM": {11: ["SP-AC-HS", "", "", "x"], 12: ["SP-AC-HS", "", "x", ""]},
        "SP-AC-HS": {11: ["disabled"], 12: ["disabled"]},
        "SP-RT-SD": {11: ["day"] + [1] * 24, 13: ["day"] + [0] * 24},
        "SP-AC-FC": {11: ["fan", 1, 2, 3, 4, 5], 12: ["fan", 6, 7, 8, 9, 10]},
    }
    data, errors = _read(tmp_path, sheets)
    assert len(errors) == 3
    for name in ("SP-CM", "SP-RT-SD", "SP-AC-FC"):
        assert any(e.startswith(name) and "重複" in e and "11行目" in e for e in errors)
    special = data["SpecialInputData"]
    assert "heatsource_performance" not in special
    assert special["room_schedule"]["day"] == [1] * 24
    assert special["flow_control"]["fan"]["a4"] == 1


@pytest.mark.parametrize("sheet,row,header,key", [
    ("SP-RT-CP", 5, "Calendar\nPattern Name", "calender"),
    ("SP-AC-CW", 8, "熱源群名称", "heatsource_chilled_water_temp"),
    ("SP-AC-WT", 8, "Heat Source Group Name", "heatsource_supply_water_temp"),
    ("SP-AC-AL", 5, "空調機群名称", "Qahu"),
    ("SP-AC-OA", 8, "Air-Conditioning Unit Group Name", "HoaDaily_delta"),
    ("SP-AC-ST", 5, "Opening Name", "window_Ivalue"),
])
def test_duplicate_columns(tmp_path, sheet, row, header, key):
    rows = {row: [header, "A", None, "A"]}
    if sheet == "SP-RT-CP":
        rows.update({i: [None, 1, None, 2] for i in range(11, 376)})
    else:
        rows[11] = rows[8770 if sheet == "SP-AC-AL" else 375] = [None, 1, None, 2]
    data, errors = _read(tmp_path, {sheet: rows})
    assert len(errors) == 1
    assert all(text in errors[0] for text in (sheet, "重複", f"B{row}", f"D{row}"))
    values = data["SpecialInputData"][key]
    assert list(values) == ["A"]
    assert (values["A"][0][0] if key == "Qahu" else values["A"][0]) == 1


def test_room_load_key_includes_floor_and_type(tmp_path):
    rows = {
        8: ["Floor", "1F", "1F", "2F", "1F"],
        9: ["空調ゾーン名称", "A", "A", "A", "A"],
        10: ["室負荷の種類", "冷房", "暖房", "冷房", "冷房"],
        375: [None, 1, 2, 3, 4],
    }
    data, errors = _read(tmp_path, {"SP-AC-RL": rows})
    assert len(errors) == 1 and "B8:B10" in errors[0] and "E8:E10" in errors[0]
    loads = data["SpecialInputData"]["Qroom"]
    assert loads["1F_A"]["冷房"][-1] == 1
    assert loads["1F_A"]["暖房"][-1] == 2
    assert loads["2F_A"]["冷房"][-1] == 3


def test_heat_source_curves_allow_intervals_and_modes(tmp_path):
    rows = {
        11: ["Turbo chiller", "Cooling", "Electricity", "Water", "Capacity ratio", 1] + [0] * 9,
        12: [None] * 5 + [2],
        13: ["ターボ冷凍機", "冷房", "電力", "水", "能力比", 3],
        14: [None] * 5 + [4],
        15: [None] * 4 + ["入力比", 5],
        16: [None, "暖房", "電力", "水", "能力比", 6],
    }
    data, errors = _read(tmp_path, {"SP-AC-HS": rows})
    assert len(errors) == 1 and "13行目" in errors[0] and "11行目" in errors[0]
    unit = data["SpecialInputData"]["heatsource_performance"]["ターボ冷凍機"]
    assert [c["下限"] for c in unit["冷房時の特性"]["能力比"]] == [1, 2]
    assert unit["冷房時の特性"]["入力比"][0]["下限"] == 5
    assert unit["暖房時の特性"]["能力比"][0]["下限"] == 6


def test_heat_source_shared_properties_cannot_be_replaced(tmp_path):
    rows = {
        11: ["H1", "Cooling", "Electricity", "Water", "Capacity ratio"],
        12: ["H1", "冷房", "電力", "水", "入力比"],
        13: ["H1", "冷房", "ガス", "水", "部分負荷特性"],
    }
    data, errors = _read(tmp_path, {"SP-AC-HS": rows})
    assert len(errors) == 1 and "燃料種類" in errors[0] and "13行目" in errors[0]
    unit = data["SpecialInputData"]["heatsource_performance"]["H1"]
    assert unit["冷房時の特性"]["燃料種類"] == "電力"


def test_ventilation_units_share_names_across_forms(tmp_path):
    ac = ["PAC", "Machine room", 4, 1, 0, "AC", 100, 0.1, None, None, None, "memo"]
    fan = [None] * 5 + ["Exhaust", 100, 0.1]
    data, errors = _read(tmp_path, {
        "F3-2": {11: ["V", 200, 0.2, None, None, None, "memo"], 12: ["PAC_fan1", 300, 0.3]},
        "F3-3": {11: ["V", *ac[1:]], 12: fan, 13: ac, 14: fan, 15: fan, 16: ac, 17: fan},
    })
    assert len(errors) == 3 and all("重複" in e for e in errors)
    assert "F3-2 11行目" in errors[0] and "F3-3 11行目" in errors[0]
    units = data["VentilationUnit"]
    assert set(units) == {"V", "PAC", "PAC_fan1", "PAC_fan2"}
    assert units["V"]["FanAirVolume"] == 200
    assert units["PAC_fan1"]["FanAirVolume"] == 300


def test_generated_fan_does_not_overwrite_explicit_reference(tmp_path):
    data, errors = _read(tmp_path, {
        "F1": {1: ["F1"], 11: ["1F", "A", "病院等", "機械室", 10] + [None] * 7 + ["memo"]},
        "F3-1": {
            11: ["1F", "A", None, None, None, "空調", "PAC", "memo"],
            12: [None] * 5 + ["給気", "PAC_fan1", "explicit"],
        },
        "F3-3": {
            11: ["PAC", "機械室", 4, 1, 0, "空調", 100, 0.1, None, None, None, "memo"],
            12: [None] * 5 + ["排気", 100, 0.1],
        },
    })
    assert len(errors) == 1 and "F3-1 12行目" in errors[0] and "F3-3 12行目" in errors[0]
    refs = data["VentilationRoom"]["1F_A"]["VentilationUnitRef"]
    assert refs["PAC_fan1"]["Info"] == "explicit"


@pytest.mark.parametrize("name", ["F7-1", "F7-3"])
def test_numeric_equipment_name_reports_duplicate_instead_of_type_error(tmp_path, name):
    row = [123, 0.9, "結晶系", "架台設置形", 10, 0, 30] if name == "F7-1" else (
        [123, 1, 1] + [0.5] * 6 + [None] * 7 + ["memo"]
    )
    _, errors = _read(tmp_path, {name: {11: row, 12: row}})
    assert any("重複" in e and "12行目" in e and "123" in e for e in errors)
