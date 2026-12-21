import numpy as np
import pytest

from spatial_analyzer import vorab_check as vc
from spatial_analyzer.rew_client import RewApiError, RewMeasurementMeta

FREQ = np.linspace(15.0, 2000.0, 12000)  # Rev. 33: Bass-Sweeps bis 2 kHz


def flat(level=75.0):
    return FREQ, np.full(FREQ.size, level)


def bell(gain_db, center=100.0, oct_width=0.3, level=75.0):
    """Glocke auf log-Frequenz: Einbruch (gain < 0) oder Ueberhoehung (gain > 0)."""
    x = np.log2(FREQ / center) / oct_width
    return FREQ, level + gain_db * np.exp(-(x ** 2))


def tilt(total_db, level=75.0):
    """Lineare Neigung ueber 60-140 Hz (log-Achse), ausserhalb konstant fortgesetzt."""
    x = np.clip(np.log2(FREQ / 60.0) / np.log2(140.0 / 60.0), 0.0, 1.0)
    return FREQ, level - total_db * x


def step(db, at=80.0, level=75.0):
    return FREQ, np.where(FREQ < at, level + db, level)


C = vc.Combo


class TestValleyDepth:
    @pytest.mark.parametrize("curve", [flat(), tilt(6.0), step(3.0), bell(+6.0)])
    def test_no_dip_gives_zero(self, curve):
        assert vc.metrics(*curve).valley_db == pytest.approx(0.0, abs=0.15)

    def test_tilt_has_std_but_no_valley(self):
        m = vc.metrics(*tilt(6.0))
        assert m.std_db > 1.0 and m.valley_db < 0.15

    def test_dip_gives_depth_and_frequency(self):
        m = vc.metrics(*bell(-6.0, center=110.0))
        assert 3.0 < m.valley_db <= 6.0
        assert m.valley_hz == pytest.approx(110.0, rel=0.05)

    def test_deeper_dip_scores_worse(self):
        assert vc.metrics(*bell(-8.0)).valley_db > vc.metrics(*bell(-4.0)).valley_db > 1.0

    def test_needs_flank_range_42_to_198_hz(self):
        f = np.linspace(55.0, 2000.0, 5000)
        with pytest.raises(vc.VorabCheckError):
            vc.metrics(f, np.full(f.size, 70.0))

    def test_nan_and_bad_input(self):
        with pytest.raises(vc.VorabCheckError):
            vc.metrics(FREQ, np.full(FREQ.size, np.nan))
        with pytest.raises(vc.VorabCheckError):
            vc.metrics(FREQ, np.zeros(10))

    @pytest.mark.parametrize("ppo", [24, 48, 96])
    def test_rew_like_log_grid(self, ppo):
        f = 15 * 2 ** (np.arange(int(np.log2(2000 / 15) * ppo)) / ppo)
        x = np.log2(f / 100.0) / 0.3
        assert 2.0 < vc.metrics(f, 75 - 6 * np.exp(-(x ** 2))).valley_db < 6.5


class TestPhaseCorrection:
    def test_ist_stand_ein_stays_without_clear_advantage(self):
        assert vc.evaluate_phase_correction([3.0, 3.1, 2.9], [2.5, 2.6, 2.4]).choose_ein

    def test_switch_to_aus_with_clear_advantage(self):
        res = vc.evaluate_phase_correction([4.0, 4.1, 3.9], [1.0, 1.1, 0.9])
        assert not res.choose_ein and "AUS" in res.text

    def test_large_spread_requires_larger_advantage(self):
        # Vorteil 2,0 dB, Streuung 1,5 dB -> noetig 3,0 dB -> EIN bleibt
        assert vc.evaluate_phase_correction([4.0, 5.5, 4.5], [2.5, 2.5, 3.0]).choose_ein

    def test_too_few_repeats_raise(self):
        with pytest.raises(vc.VorabCheckError):
            vc.evaluate_phase_correction([1.0], [1.0, 1.0])


def M(valley, std=1.0):
    return vc.Metrics(valley, std, 100.0)


class TestStage2:
    def test_smallest_valley_wins(self):
        p = {C(80, "60", 135): M(1.0), C(90, "80", 135): M(3.0)}
        _, winner, _ = vc.choose_stage2(p, p)
        assert winner.combo == C(80, "60", 135)

    def test_tie_prefers_smaller_std_then_higher_hp(self):
        p = {C(80, "60", 135): M(1.0, std=1.0), C(90, "60", 135): M(1.3, std=1.0), C(90, "80", 135): M(1.2, std=2.0)}
        _, winner, note = vc.choose_stage2(p, p)
        assert winner.combo == C(90, "60", 135) and "3 Kandidat" in note

    def test_tie_width_grows_with_repeat_difference(self):
        p = {C(80, "60", 135): M(1.0, std=2.0), C(90, "60", 135): M(1.9, std=1.0)}
        _, w_small, _ = vc.choose_stage2(p, p, repeat_diff_db=0.0)
        _, w_large, _ = vc.choose_stage2(p, p, repeat_diff_db=0.5)
        assert w_small.combo.hp == 80 and w_large.combo.hp == 90

    def test_single_position_reported_and_nothing_raises(self):
        _, _, note = vc.choose_stage2({C(90, "80", 135): M(1), C(80, "60", 135): M(1)}, {C(90, "80", 135): M(1)})
        assert "nur an einer Position" in note
        with pytest.raises(vc.VorabCheckError):
            vc.choose_stage2({C(80, "60", 135): M(1)}, {})


class TestEvaluateEndToEnd:
    def _data(self):
        return {
            "VC_PK_EIN_1": bell(-6), "VC_PK_EIN_2": bell(-6), "VC_PK_EIN_3": bell(-6),
            "VC_PK_AUS_1": bell(-1), "VC_PK_AUS_2": bell(-1), "VC_PK_AUS_3": bell(-1),
            "VC_S1_HP80_LP60_135": bell(-7), "VC_S1_HP90_LP80_135": bell(-2),
            "VC_S1_HP90_LPBYP_135": tilt(6), "VC_S1_HP90_LP80_090": bell(-4),
            "VC_S2_HP90_LP80_135_P01": bell(-2), "VC_S2_HP90_LP80_135_P04": bell(-2.5),
            "VC_S2_HP80_LP60_135_P01": bell(-7), "VC_S2_HP80_LP60_135_P04": bell(-7),
            "KC_HP90_LP80_135": bell(-2), "KC_HP90_LPBYP_135": bell(-5),
        }

    def test_old_partial_fixture_is_not_a_full_run(self):
        out = []
        res = vc.evaluate(self._data(), out.append)
        assert "s2" not in res
        assert "VORSCHLAG" not in "\n".join(out)

    def _full(self, pilot=False):
        data = {k: v for k, v in self._data().items() if not k.startswith(("VC_S1", "VC_S2"))}
        curves = {"HP90_LPBYP_135": tilt(6), "HP90_LP80_135": bell(-2),
                  "HP90_LP60_135": bell(-3), "HP80_LP60_135": bell(-7),
                  "HP80_LP80_135": bell(-8), "HP80_LPBYP_135": bell(-9),
                  "HP90_LPBYP_090": bell(-4), "HP90_LPBYP_180": bell(-5)}
        for i, (combo, curve) in enumerate(curves.items()):
            data[f"VC_S1_{combo}"] = curve
            if i < 3 or pilot:
                data[f"VC_S2_{combo}_P01"] = curve
                data[f"VC_S2_{combo}_P04"] = bell(-9) if i == 0 else curve
        return data

    def test_full_run(self):
        out = []
        res = vc.evaluate(self._full(), out.append)
        assert not res["pk"].choose_ein  # AUS klar besser -> Wechsel
        assert res["s1"][0].combo == C(90, "BYP", 135)  # Neigung zaehlt nicht als Tal
        assert res["s2"][1].combo == C(90, "80", 135)
        assert res["kc"][0].combo == C(90, "80", 135)
        text = "\n".join(out)
        assert "VORSCHLAG fuer Block 2 und 3: KEF HP 90 / Saxx LP 80 / 135 Grad" in text
        assert "Annahmen" in text and "Wiederholdifferenz P01" in text

    @pytest.mark.parametrize("missing", [
        "VC_PK_EIN_3", "VC_PK_AUS_1", "VC_S1_HP80_LP60_135", "VC_S1_HP90_LPBYP_090",
        "VC_S2_HP90_LP80_135_P04", "VC_S2_HP90_LP60_135_P01",
    ])
    def test_missing_evidence_blocks_recommendation(self, missing):
        data = self._full()
        del data[missing]
        out = []
        result = vc.evaluate(data, out.append)
        assert "s2" not in result and "VORSCHLAG" not in "\n".join(out)
        if missing.startswith("VC_PK"):
            assert "pk" not in result

    def test_wrong_repeat_id(self):
        data = self._full()
        data["VC_PK_AUS_4"] = data.pop("VC_PK_AUS_1")
        assert "pk" not in vc.evaluate(data, lambda _: None)

    def test_wrong_phase_pair(self):
        data = self._full()
        data["VC_S1_HP80_LP60_090"] = data.pop("VC_S1_HP90_LPBYP_090")
        assert "s2" not in vc.evaluate(data, lambda _: None)

    def test_optional_fourth_must_be_paired(self):
        data = self._full()
        data["VC_S2_HP90_LPBYP_090_P01"] = bell(-4)
        assert "s2" not in vc.evaluate(data, lambda _: None)
        data["VC_S2_HP90_LPBYP_090_P04"] = bell(-4)
        assert len(vc.evaluate(data, lambda _: None)["s2"][0]) == 4

    def test_duplicates_in_direct_evaluation(self):
        data = self._full()
        data["vc_pk_ein_01"] = flat()
        with pytest.raises(vc.VorabCheckError, match="doppelt"):
            vc.evaluate(data, lambda _: None)

    def test_single_control_is_not_an_optimum(self):
        out = []
        vc.evaluate({"KC_HP80_LPBYP_135": flat()}, out.append)
        assert "Vergleichsmessung fehlt" in "\n".join(out)
        assert "Optimum" not in "\n".join(out)

    def test_wrong_finalist(self):
        data = self._full()
        for pos in ("P01", "P04"):
            data["VC_S2_HP80_LP80_135_" + pos] = data.pop("VC_S2_HP90_LP60_135_" + pos)
        assert "s2" not in vc.evaluate(data, lambda _: None)

    def test_pilot_needs_all_eight_pairs(self):
        assert "s2" not in vc.evaluate(self._full(), lambda _: None, pilot=True)
        data = self._full(pilot=True)
        assert len(vc.evaluate(data, lambda _: None, pilot=True)["s2"][0]) == 8
        del data["VC_S2_HP80_LP60_135_P04"]
        assert "s2" not in vc.evaluate(data, lambda _: None, pilot=True)

    def test_partial_data_does_not_abort(self):
        out = []
        res = vc.evaluate({"VC_PK_EIN_1": flat(), "VC_PK_EIN_2": flat(), "VC_S2_HP90_LP80_135_P01": bell(-2),
                           "VC_S1_HP80_LP60_135": bell(-3)}, out.append)
        text = "\n".join(out)
        assert text.count("unvollstaendig") == 2 and "s1" in res and "Annahmen" in text

    def test_names_are_case_insensitive_and_bypass_parsed(self):
        res = vc.evaluate({"vc_s1_hp90_lpbyp_180": bell(-3)}, lambda _: None)
        assert res["s1"][0].combo == C(90, "BYP", 180)


class _Client:
    def __init__(self, titles):
        self.titles = titles

    def list_measurements(self):
        return [RewMeasurementMeta(uuid=f"u{i}", title=t, is_sweep=True, raw={}) for i, t in enumerate(self.titles)]

    def get_frequency_response(self, uuid):
        f, s = bell(-2)
        return {"freq_hz": f, "spl_db": s, "unit": "SPL"}


class TestFetchAndCli:
    def test_fetch_filters_by_schema(self):
        data = vc._fetch(_Client(["VC_S1_HP80_LP60_135", "B1_P01_L", "ZB_P01_L1", "KC_HP90_LP80_135"]), lambda _: None)
        assert set(data) == {"VC_S1_HP80_LP60_135", "KC_HP90_LP80_135"}

    @pytest.mark.parametrize("unit", ["dBFS", "s", None])
    def test_fetch_rejects_non_spl_before_ranking(self, unit):
        class WrongUnit(_Client):
            def get_frequency_response(self, uuid):
                fr = super().get_frequency_response(uuid)
                if uuid == "u1":
                    if unit is None:
                        del fr["unit"]
                    else:
                        fr["unit"] = unit
                return fr

        client = WrongUnit(["VC_S1_HP80_LP60_135", "VC_S1_HP90_LP80_135"])
        with pytest.raises(RewApiError, match="VC_S1_HP90_LP80_135.*Einheit.*SPL"):
            vc._fetch(client, lambda _: None)

    def test_normalised_duplicates_raise(self):
        for a, b in (("VC_S1_HP90_LP60_090", "VC_S1_HP90_LP60_90"), ("VC_PK_EIN_1", "VC_PK_EIN_01")):
            with pytest.raises(vc.VorabCheckError, match="doppelt"):
                vc._fetch(_Client([a, b]), lambda _: None)

    def test_misnamed_measurements_warn(self):
        out = []
        assert vc._fetch(_Client(["VC_S1_HP90_LP_LFE_135", "KC-HP90-LP80-135"]), out.append) == {}
        assert sum("passt nicht zum Namensschema" in line for line in out) == 2

    def test_cli_codes(self, monkeypatch, capsys):
        monkeypatch.setattr("spatial_analyzer.rew_client.ReadOnlyRewClient", lambda **kw: _Client(["B1_P01_L"]))
        assert vc.main([]) == 2

        class Broken:
            def list_measurements(self):
                raise RewApiError("REW nicht erreichbar")

        monkeypatch.setattr("spatial_analyzer.rew_client.ReadOnlyRewClient", lambda **kw: Broken())
        assert vc.main([]) == 1
        monkeypatch.setattr(
            "spatial_analyzer.rew_client.ReadOnlyRewClient",
            lambda **kw: _Client(["VC_S2_HP80_LP60_135_P01", "VC_S2_HP80_LP60_135_P04"]),
        )
        assert vc.main([]) == 2
        assert "VORSCHLAG" not in capsys.readouterr().out


def _rbj(gain, f0, q, fs=48000.0):
    a_ = 10 ** (gain / 40)
    w = 2 * np.pi * f0 / fs
    al = np.sin(w) / (2 * q)
    b = [1 + al * a_, -2 * np.cos(w), 1 - al * a_]
    a = [1 + al / a_, -2 * np.cos(w), 1 - al / a_]
    z = np.exp(-1j * 2 * np.pi * FREQ / fs)
    h = (b[0] + b[1] * z + b[2] * z ** 2) / (a[0] + a[1] * z + a[2] * z ** 2)
    return FREQ, 75 + 20 * np.log10(np.abs(h))


class TestReviewFixesD:
    """Review PR #70 (Taltiefe)."""

    @pytest.mark.parametrize("gain,f0,q,expected", [(-6, 115, 3, 4.6), (-4, 100, 2, 2.5), (-6, 100, 1.4, 2.8),
                                                    (6, 115, 3, 0.0)])
    def test_rbj_regression_close_to_fable_reference(self, gain, f0, q, expected):
        # Fable-Review 4 nennt 4,8 / 2,6 / 2,9 / 0 dB (eigene Glaettungsdetails): Abweichung < 0,3 dB.
        assert vc.metrics(*_rbj(gain, f0, q)).valley_db == pytest.approx(expected, abs=0.3)

    def test_grid_contains_band_edges(self):
        grid = vc.anchored_grid((42.0, 198.0))
        assert 60.0 in grid and 140.0 in grid
        assert np.all(np.diff(grid) > 0)

    @pytest.mark.parametrize("center", [60.0, 140.0])
    def test_dip_exactly_at_band_edge_counts(self, center):
        assert vc.metrics(*bell(-6, center=center, oct_width=0.1)).valley_db > 3.0

    def test_dip_well_outside_band_does_not_count(self):
        assert vc.metrics(*bell(-6, center=45.0, oct_width=0.05)).valley_db < 0.2

    def test_two_dips_deeper_one_wins(self):
        f, a = bell(-6, center=70.0, oct_width=0.1)
        _, b = bell(-3, center=120.0, oct_width=0.1)
        m = vc.metrics(f, a + b - 75)
        assert m.valley_hz == pytest.approx(70.0, rel=0.03)

    def test_monotone_falling_curve_has_no_valley(self):
        assert vc.metrics(FREQ, 90 - 10 * np.log2(FREQ / 15)).valley_db == pytest.approx(0.0, abs=1e-9)

    def test_pk_advantage_exactly_at_margin_keeps_ein(self):
        assert vc.evaluate_phase_correction([3.0, 3.0], [2.0, 2.0]).choose_ein

    def test_no_valley_label_and_hints(self):
        out = []
        vc.evaluate({"VC_S1_HP90_LPBYP_135": tilt(6), "VC_S1_HP80_LP60_135": bell(-4),
                     "VC_S1_HP80_LP80_135": bell(-4.1), "VC_S1_HP90_LP60_135": bell(-4.2),
                     "VC_S2_HP90_LP80_135_P01": bell(-2), "VC_S2_HP90_LP80_135_P04": bell(-2)}, out.append)
        text = "\n".join(out)
        assert "kein Tal" in text and "nan" not in text
        assert "Platz 4" in text and "Wiederholdifferenz unbekannt" in text
