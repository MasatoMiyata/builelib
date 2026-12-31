"""様式2-4の選択肢、WEBPRO互換表記、計算用JSONの対応を検証する。"""
import copy
import json
from pathlib import Path

import pytest
import xlrd

from builelib import database_loader
from builelib.input import make_inputdata, parse_input_sheet
from builelib.systems import airconditioning


ROOT = Path(__file__).resolve().parents[1]
COMPASS = ("北", "北東", "東", "南東", "南", "南西", "西", "北西")
SUN = "日の当たる外壁"
SHADE = "日の当たらない外壁"


@pytest.fixture
def messages(monkeypatch):
    result = {"error": [], "warning": []}
    monkeypatch.setattr(make_inputdata, "validation", result)
    return result


def test_all_orientation_options_in_both_languages(messages):
    expected = {d: (d, SUN) for d in COMPASS}
    expected.update({f"{d}（日陰）": (d, SHADE) for d in COMPASS})
    expected.update({
        "水平（上）": ("水平（上）", SUN),
        "水平（上・日陰）": ("水平（上）", SHADE),
        "水平（下）": ("水平（下）", SHADE),
    })
    options = make_inputdata.get_input_options()["方位"]
    assert len(options) == 19 and set(options) == set(expected)
    en = database_loader.load_translations("en")["common_orientation"]
    for label, pair in expected.items():
        assert make_inputdata._envelope_orientation(label, 11) == pair
        assert make_inputdata._envelope_orientation(en[label], 11) == pair
    assert messages == {"warning": [], "error": []}


@pytest.mark.parametrize("suffix", ["", "_sample_001", "_sample_002", "_English", "_English_sample_001"])
def test_templates_keep_webpro_orientation_choices(suffix):
    filename = ROOT / "examples" / f"Builelib_inputSheet{suffix}.xlsx"
    options = [*COMPASS, "水平", "日陰"]
    if "English" in suffix:
        en = database_loader.load_translations("en")["common_orientation"]
        options = [en[value] for value in options]
    with xlrd.open_workbook(str(filename), on_demand=True) as workbook:
        assert workbook.sheet_by_name("data").col_values(11, 1, 11) == options


@pytest.mark.parametrize("label, direction, kind", [
    ("水平", "水平（上）", SUN), ("Horizontal", "水平（上）", SUN),
    ("日陰", "水平（下）", SHADE), ("Shaded", "水平（下）", SHADE),
])
def test_webpro_aliases(messages, label, direction, kind):
    assert make_inputdata._envelope_orientation(label, 23) == (direction, kind)
    assert not messages["error"]
    warning, = messages["warning"]
    assert "23行目" in warning and direction in warning


@pytest.mark.parametrize("label", ["", "南南東（日陰）", "水平（下・日陰）"])
def test_unknown_direction_is_not_accepted_by_removing_shade_suffix(messages, label):
    make_inputdata._envelope_orientation(label, 17)
    assert "17行目" in messages["error"][0]


def test_direction_and_shade_survive_ground_override(monkeypatch):
    # サンプルの先頭壁・追加壁・次ゾーンの方位だけを差し替える。
    find_sheet = make_inputdata._find_form_sheet

    def sample_sheet(workbook, name):
        sheet = find_sheet(workbook, name)
        if name == "F2-4":
            read = sheet.row_values

            def row_values(i):
                row = list(read(i))
                if i in (10, 11, 12):
                    row[2] = {10: "南（日陰）", 11: "北（日陰）", 12: "日陰"}[i]
                return row

            monkeypatch.setattr(sheet, "row_values", row_values)
        return sheet

    monkeypatch.setattr(make_inputdata, "_find_form_sheet", sample_sheet)
    result = parse_input_sheet(ROOT / "examples/Builelib_inputSheet_sample_001.xlsx")
    assert not result.errors
    walls = result.data["EnvelopeSet"]["1F_ロビー"]["WallList"]
    assert (walls[0]["Direction"], walls[0]["WallType"]) == ("南", SHADE)
    assert (walls[1]["Direction"], walls[1]["WallType"]) == ("北", "地盤に接する外壁")
    assert walls[1]["OriginalWallType"] == SHADE
    floor = result.data["EnvelopeSet"]["1F_EVホール"]["WallList"][0]
    assert (floor["Direction"], floor["WallType"]) == ("水平（下）", "地盤に接する外壁")


@pytest.mark.parametrize("direction", ["南", "水平（上）", "水平（下）"])
def test_shade_removes_only_solar_gain(direction):
    data = json.loads((ROOT / "tests/airconditioning/ACtest_Case001.json").read_text(encoding="utf-8"))
    zone = "1F_事務室"
    wall = data["EnvelopeSet"][zone]["WallList"][0]
    wall.update(Direction=direction, WallType=SHADE)
    # 同じ面の外壁日射吸収率と窓の日よけ係数だけをゼロにした場合と照合。
    reference = copy.deepcopy(data)
    exposed = reference["EnvelopeSet"][zone]["WallList"][0]
    exposed["WallType"] = SUN
    reference["WallConfigure"][wall["WallSpec"]]["solarAbsorptionRatio"] = 0
    exposed["WindowList"][0]["EavesID"] = "遮蔽"
    reference["ShadingConfigure"]["遮蔽"] = {"shadingEffect_C": 0, "shadingEffect_H": 0}
    actual = airconditioning.calc_energy(data)["Qroom"][zone]
    expected = airconditioning.calc_energy(reference)["Qroom"][zone]
    for mode in ("冷房", "暖房"):
        key = f"年間室負荷（{mode}）[MJ]"
        assert actual[key] == pytest.approx(expected[key], rel=1e-10)
