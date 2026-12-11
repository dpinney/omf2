import unittest

import numpy as np
import pandas as pd

from omf.solvers.mohca_cl import sandia_TCHC as thermal


class ThermalCapacityTests(unittest.TestCase):
    def setUp(self):
        self.mapping = pd.DataFrame({'busname': ['a', 'b'], 'Transformer Index': [1, 1]})
        rng = np.random.default_rng(10)
        self.currents = rng.uniform(1, 20, (2, 2, 24))
        self.impedances = [.1 + .2j, .2 + .1j]
        self.readings = []
        for bus, z, (ip, iq) in zip('ab', self.impedances, self.currents):
            volts = 120 - z.real * ip - z.imag * iq
            self.readings.append(pd.DataFrame(dict(
                busname=bus, datetime=pd.date_range('2024-01-01', periods=24, freq='h'),
                v_reading=volts, kw_reading=volts * ip / 1000, kvar_reading=volts * iq / 1000)))

    def test_customer_sums_follow_timestamps_not_csv_row_order(self):
        a, b = self.readings
        results = thermal.get_est_xfmr_measurements(pd.concat([a, b.iloc[::-1]]), self.mapping)
        for quantity in ['kw_reading', 'kvar_reading']:
            np.testing.assert_allclose(results[quantity], a[quantity] + b[quantity])
        # A missing and duplicated reading can leave the same row count.
        with self.assertRaisesRegex(ValueError, 'timestamp'):
            thermal.get_est_xfmr_measurements(pd.concat([a, b.iloc[1:], b.tail(1)]), self.mapping)

    def test_inductive_load_voltage_drop_is_added_back_at_the_transformer(self):
        results = thermal.get_est_xfmr_measurements(pd.concat(self.readings), self.mapping)
        # The linear fit recovers the impedances simulated in setUp.
        # The reconstructed upstream voltage has a 120 V real component.
        estimates = [np.hypot(120, z.imag * ip - z.real * iq)
                     for z, (ip, iq) in zip(self.impedances, self.currents)]
        np.testing.assert_allclose(results.v_reading, np.mean(estimates, axis=0))

    def test_capacitive_kvar_is_forward_flow_when_customers_import_kw(self):
        parts = []
        estimates = []
        for part, z, (ip, iq) in zip(self.readings, self.impedances, self.currents):
            iq = -iq
            volts = 120 - z.real * ip - z.imag * iq
            parts.append(part.assign(v_reading=volts, kw_reading=volts*ip/1000, kvar_reading=volts*iq/1000))
            estimates.append(np.hypot(120, z.imag * ip - z.real * iq))
        result = thermal.get_est_xfmr_measurements(pd.concat(parts), self.mapping)
        np.testing.assert_allclose(result.v_reading, np.mean(estimates, axis=0))

        # Use the same two impedance profiles as neighboring single-customer transformers.
        data = pd.concat([part.assign(**{'Transformer Index': i}) for i, part in enumerate(parts, 1)])
        info = pd.DataFrame({'Transformer Index': [1, 2], 'nearby_idx': [[2], [1]]})
        lookup = pd.DataFrame({'kVA': [10, 25], 'R_ohms_LV': [.1, .2], 'X_ohms_LV': [.2, .1]})
        self.assertEqual(thermal.get_xfmr_sizes(info, data, lookup).kVA_estimated.tolist(), [10, 25])

    def test_export_only_transformer_has_unknown_voltage(self):
        data = pd.concat(self.readings).assign(kw_reading=-1)
        result = thermal.get_est_xfmr_measurements(data, self.mapping)
        self.assertTrue(result.v_reading.isna().all())
        self.assertTrue(result.kw_reading.eq(-2).all())

    def test_exact_fit_votes_do_not_default_to_first_catalog_entry(self):
        info = pd.DataFrame({'Transformer Index': [1, 2], 'nearby_idx': [[2], [1]]})
        # A zero measured drop estimates zero impedance at both sites.
        data = pd.concat([part.assign(v_reading=120, **{'Transformer Index': i})
                          for i, part in enumerate(self.readings, 1)])
        lookup = pd.DataFrame({'kVA': [5, 100], 'R_ohms_LV': [.5, .01], 'X_ohms_LV': [.5, .01]})
        estimates = thermal.get_xfmr_sizes(info, data, lookup)
        self.assertEqual(estimates.kVA_estimated.tolist(), [100, 100])
        self.assertEqual(estimates.conf_score.tolist(), [1, 1])

    def test_fixed_target_power_factor_cannot_identify_transformer_impedance(self):
        info = pd.DataFrame({'Transformer Index': [1, 2], 'nearby_idx': [[2], [1]]})
        data = pd.concat([part.assign(**{'Transformer Index': i}) for i, part in enumerate(self.readings, 1)])
        target = data['Transformer Index'] == 1
        data.loc[target, 'kvar_reading'] = .5 * data.loc[target, 'kw_reading']
        estimates = thermal.get_xfmr_sizes(info, data, thermal.init_xf_lookup())
        self.assertTrue(np.isnan(estimates.kVA_estimated.iloc[0]))
        self.assertTrue(np.isfinite(estimates.kVA_estimated.iloc[1]))

    def test_no_usable_peer_does_not_imply_first_catalog_rating(self):
        data = self.readings[0].assign(**{'Transformer Index': 1})
        peer = self.readings[1].assign(**{'Transformer Index': 2, 'kw_reading': -1})
        for neighbors in [[], [2]]:
            info = pd.DataFrame({'Transformer Index': [1], 'nearby_idx': [neighbors]})
            estimates = thermal.get_xfmr_sizes(info, pd.concat([data, peer]), thermal.init_xf_lookup())
            result = thermal.get_customer_tchc(self.mapping, data, info.join(estimates), 1.2, False, .9)
            self.assertTrue(result[['Transformer kVA', 'TCHC (kW)']].isna().all().all())
