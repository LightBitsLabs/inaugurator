import argparse
import sys
import types
import unittest
import inaugurator


def _ceremony():
    "The ceremony imports the osmosis python package, which the unit tests do not install."
    if "inaugurator.osmosiscleanup" not in sys.modules:
        try:
            from inaugurator import osmosiscleanup
        except ImportError:
            stub = types.ModuleType("inaugurator.osmosiscleanup")
            inaugurator.osmosiscleanup = sys.modules["inaugurator.osmosiscleanup"] = stub
    from inaugurator import ceremony
    return ceremony


class Test(unittest.TestCase):
    def setUp(self):
        self.ceremony = _ceremony()
        self.prepared = []
        self.originals = (self.ceremony.partitiontable.PartitionTable, self.ceremony.lvmetad.Lvmetad)
        test = self

        class PartitionTable:
            def __init__(self, device, layoutScheme, hypervisor):
                pass

            def prepare(self, ** kwargs):
                test.prepared.append(kwargs)

            def getBootPartitionPath(self):
                return "/dev/sda2"
        self.ceremony.partitiontable.PartitionTable = PartitionTable
        self.ceremony.lvmetad.Lvmetad = lambda: None

    def tearDown(self):
        self.ceremony.partitiontable.PartitionTable, self.ceremony.lvmetad.Lvmetad = self.originals

    def _createPartitionTable(self, source, clearDisk=False):
        class Bare(self.ceremony.Ceremony):
            def __init__(self):
                pass
        tested = Bare()
        tested._args = argparse.Namespace(
            inauguratorSource=source, inauguratorClearDisk=clearDisk, inauguratorPartitionLayout="GPT",
            hypervisor=False)
        tested._targetDevice = "/dev/sda"
        tested._createPartitionTable()

    def test_aDiskThatGetsItsLabelFromElsewhereMayBeRebuilt(self):
        for source in ("network", "DOK", "CDROM"):
            self._createPartitionTable(source)
        self.assertEquals(self.prepared, [dict(clearFirst=False, rebuildOnFailure=True)] * 3)

    def test_aDiskThatHoldsTheLabelToInstallIsNotRebuilt(self):
        self._createPartitionTable("local")
        self.assertEquals(self.prepared, [dict(clearFirst=False, rebuildOnFailure=False)])

    def test_passesARequestToClearTheDisk(self):
        self._createPartitionTable("network", clearDisk=True)
        self.assertEquals(self.prepared, [dict(clearFirst=True, rebuildOnFailure=True)])



class _CheckedIn(Exception):
    pass


class TestSelfTestRoom(unittest.TestCase):
    def setUp(self):
        self.ceremony = _ceremony()
        self.calls = []
        self.overThreshold = False
        calls = self.calls
        test = self
        module = self.ceremony

        class TalkToServer:
            def __init__(self, amqpURL, myID):
                pass

            def checkIn(self, hwinfo):
                calls.append('checkIn')
                raise _CheckedIn()

        class Bare(module.Ceremony):
            def __init__(self):
                pass

            def try_to_remove_osmosis(self, destination, do_hard_cleanup=False):
                calls.append('cleanup')

            def _sync(self):
                calls.append('sync')

            def send_hwinfo(self, url):
                calls.append('scan')

        patches = [
            (module.talktoserver, 'TalkToServer', TalkToServer),
            (module.debugthread, 'DebugThread', lambda: None),
            (module.network, 'list_devices_info', lambda: []),
            (module.dirsize, 'check_storage_size_over_threshold',
             lambda destination, threshold: test.overThreshold),
        ]
        for owner, name, value in patches:
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        self.tested = Bare()
        self.tested._args = argparse.Namespace(
            inauguratorIsNetworkAlreadyConfigured=True, inauguratorServerAMQPURL='amqp://server',
            inauguratorMyIDForServer='rack01-server01', inauguratorSelfTestServerUrl='selftest')

    def _checkIn(self):
        self.assertRaises(_CheckedIn, self.tested._osmosFromNetwork, '/destRoot')

    def test_aFullDiskIsCleanedAndSyncedBeforeTheScan(self):
        self.overThreshold = True
        self._checkIn()
        self.assertEquals(self.calls, ['cleanup', 'sync', 'scan', 'checkIn'])

    def test_aDiskWithRoomIsScannedAsIs(self):
        self._checkIn()
        self.assertEquals(self.calls, ['scan', 'checkIn'])


if __name__ == '__main__':
    unittest.main()
