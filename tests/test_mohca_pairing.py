import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from omf.solvers.mohca_cl import transformer_customer_mapping_isu as pairing


class MeterGroupingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.meter = self.folder / 'meter.csv'
        self.coords = self.folder / 'coords.csv'
        self.times = pd.date_range('2024-01-02', periods=72, freq='h')

    def frame(self, bus, scale):
        kw = np.arange(len(self.times)) ** 2 * scale / 1000
        return pd.DataFrame(dict(busname=bus, datetime=self.times, kw_reading=kw,
                                 v_reading=240 - kw))

    def test_grouping_aligns_meter_steps_and_coordinates_by_id(self):
        a, b, c = (self.frame(bus, i) for i, bus in enumerate(['001', '1', 'C'], 1))
        pd.concat([a, b.iloc[::-1], c]).to_csv(self.meter, index=False)
        power, voltage, *_ = pairing.transform_input_to_matrices(self.meter, 3)
        np.testing.assert_allclose(power[:, 1], b.kw_reading)
        np.testing.assert_allclose(voltage[:, 1], b.v_reading / 240)
        self.coords.write_text('busname,X,Y\n1,3,4\nC,3,0\n001,0,0\n')
        with patch.object(pairing, 'generate_connection_results_exact',
                          return_value=[[1, 3], [2]]) as cluster:
            result = pairing.get_groupings(self.meter, self.folder / 'out.csv', 2, True, self.coords)
        np.testing.assert_allclose(cluster.call_args.args[4], [[0, 5, 3], [5, 0, 4], [3, 4, 0]])
        self.assertEqual(result.values.tolist(), [['001', 1, 0, 0], ['1', 2, 3, 4], ['C', 1, 3, 0]])

    def test_misaligned_timestamps_do_not_produce_correlations(self):
        a, b = self.frame('a', 1), self.frame('b', 2)
        b.loc[1, 'datetime'] = b.loc[0, 'datetime']
        pd.concat([a, b]).to_csv(self.meter, index=False)
        with self.assertRaisesRegex(ValueError, 'timestamp'):
            pairing.transform_input_to_matrices(self.meter, 2)

    def test_full_leap_february_counts_toward_four_subhourly_months(self):
        self.times = pd.date_range('2024-01-01', '2024-04-30 23:30', freq='30min')
        self.frame('a', 1).to_csv(self.meter, index=False)
        power, *_ = pairing.transform_input_to_matrices(self.meter, 1)
        # As with hourly data, drop Jan 1 and Feb 29 before correlation.
        self.assertEqual(power.shape, ((31 + 29 + 31 + 30 - 2) * 48, 1))
