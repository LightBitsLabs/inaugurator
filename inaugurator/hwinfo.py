from inaugurator import sh
from inaugurator.sed import Sed
import ctypes
import json
import os
import threading
import time
from subprocess import CalledProcessError

FDATASYNC_TEST_PATH = '/destRoot/fdatasync_test'
FDATASYNC_BLOCK_SIZE = 2300
FDATASYNC_MAX_WRITES = 10000
FDATASYNC_MAX_SECONDS = 10.0
FDATASYNC_TIMEOUT_SECONDS = 30


def get_cpus():
    try:
        r = sh.run("lscpu --json")
        d = json.loads(r)
        ret = dict()
        for prop in d.get('lscpu'):
            ret.update({prop['field'].strip(':').strip('(s)'): prop['data']})
        return ret
    except Exception as e:
        return {'error': e.message}


def get_nvdimm():
    try:
        r = sh.run('ndctl list -vv')
        return json.loads(r)
    except Exception as e:
        return []

def get_fio():
    try:
        r = sh.run('fio --name=randwrite --ioengine=libaio --iodepth=1 --rw=randwrite --bs=4k --direct=1 --numjobs=1 --size=10m --time_base=1 --runtime=10 --group_reporting --filename=/destRoot/fio_test --output-format=json')
        return json.loads(r)
    except Exception as e:
        {'error': e.message, 'command': sh.run('fio --name=randwrite --ioengine=libaio --iodepth=1 --rw=randwrite --bs=4k --direct=1 --numjobs=1 --size=10m --time_base=1 --runtime=10 --group_reporting --filename=/destRoot/fio_test --output-format=json')}


def _preallocate(fd, length):
    err = ctypes.CDLL('libc.so.6').posix_fallocate(fd, ctypes.c_long(0), ctypes.c_long(length))
    if err:
        raise OSError(err, os.strerror(err))


def _fdatasync_latencies(path):
    block = b'\0' * FDATASYNC_BLOCK_SIZE
    deadline = time.time() + FDATASYNC_MAX_SECONDS
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        # etcd preallocates its WAL files the same way: each overwrite then also
        # converts an unwritten extent, which fdatasync must commit.
        _preallocate(fd, FDATASYNC_BLOCK_SIZE * FDATASYNC_MAX_WRITES)
        os.fsync(fd)
        latencies = []
        while len(latencies) < FDATASYNC_MAX_WRITES and time.time() < deadline:
            start = time.time()
            os.write(fd, block)
            os.fdatasync(fd)
            latencies.append(time.time() - start)
        if not latencies:
            raise RuntimeError('preallocation used the whole %s seconds' % FDATASYNC_MAX_SECONDS)
        return latencies
    finally:
        os.close(fd)
        os.unlink(path)


def summarize_latencies(latencies):
    ordered = sorted(latencies)
    count = len(ordered)
    return {
        'block_size': FDATASYNC_BLOCK_SIZE,
        'count': count,
        'iops': round(count / sum(ordered), 1),
        'p50_ms': round(ordered[count // 2] * 1000, 3),
        'p99_ms': round(ordered[min(count - 1, int(count * 0.99))] * 1000, 3),
        'max_ms': round(ordered[-1] * 1000, 3),
    }


def get_fdatasync(path=FDATASYNC_TEST_PATH, timeout=FDATASYNC_TIMEOUT_SECONDS):
    """Latency of a small sequential write followed by fdatasync, etcd's WAL write pattern."""
    result = {}

    def measure():
        try:
            result['summary'] = summarize_latencies(_fdatasync_latencies(path))
        except Exception as e:
            result['error'] = str(e)
    # A thread blocked on a hung disk cannot be killed; it is abandoned so the scan and the
    # check-in that waits for it go on.
    worker = threading.Thread(target=measure)
    worker.daemon = True
    worker.start()
    worker.join(timeout)
    if worker.isAlive():
        return {'error': 'did not finish in %s seconds' % timeout}
    if 'summary' in result:
        return result['summary']
    return {'error': result['error']}


def get_nvme_list(selftest_url=None):
    """
    "mdev -s" scans /sys/class/xxx, looking for directories which have dev
     file (it is of the form "M:m\n"). Example: /sys/class/tty/tty0/dev
     contains "4:0\n". Directory name is taken as device name, path component
     directly after /sys/class/ as subsystem. In this example, "tty0" and "tty".
     Then mdev creates the /dev/device_name node.
     If /sys/class/.../dev file does not exist, mdev still may act
     on this device: see "@|$|*command args..." parameter in config file.
    """
    try:
        sh.run("mdev -s")
        r = sh.run("nvme list -o json")
        nvme_list = json.loads(r)
        sed_obj = Sed(nvme_list, selftest_url)
        if not sed_obj.seds:
            return nvme_list
        sed_obj.reset_seds()
        for nvme in nvme_list["Devices"]:
            isn = nvme["SerialNumber"]
            sed = sed_obj.get_sed(isn)
            if not sed:
                continue
            nvme["is_sed"] = True
            err = sed.get("error")
            if err:
                nvme["error"] = err
        return nvme_list
    except Exception as e:
        return {'error': e.message}


def get_ssd_per_numa():
    try:
        ssd_raw = sh.run("cat /sys/class/nvme/nvme*/device/numa_node")

        ssd_per_numa = {'numa0': list(ssd_raw).count('0') + list(ssd_raw).count('3'), 'numa1': list(ssd_raw).count('1') + list(ssd_raw).count('2')}

        return ssd_per_numa
    except Exception as e:
        return {}


def get_loaded_nvme_devices():
    try:
        r = sh.run("ls /dev | grep nvme")
        return r.split("\n")[:-1]
    except Exception as e:
        return []


def get_lspci_lf():
    '''
    lspci indicate if exist and if lightfield is overpassed
    '''
    try:
        r = sh.run('lspci|grep -iE "8764|1d9a"')
        lines = r.strip().split('\n')
        lf_pci_lst = {}
        for line in lines:
            port, val = line.split(".", 1)
            lf_pci_lst[str(port).strip()] = val[2:]
        return lf_pci_lst
    except CalledProcessError as e:
        if e.returncode == 1:  # found no device
            return {}
        return {'errcode': e.returncode, 'error': e.output}
    except Exception as e:
        return {'error': e.message}


def get_lshw():
    try:
        r = sh.run("lshw -json")
        return json.loads(r)
    except Exception as e:
        return {}


def numa_mem():
    '''
    output for reference:
    available: 2 nodes (0-1)
    node 0 cpus: 0 1 2 3 4 5 6 7 8 9 10 11 12 13 28 29 30 31 32 33 34 35 36 37 38 39 40 41
    node 0 size: 96521 MB
    node 0 free: 19207 MB
    node 1 cpus: 14 15 16 17 18 19 20 21 22 23 24 25 26 27 42 43 44 45 46 47 48 49 50 51 52 53 54 55
    node 1 size: 96740 MB
    node 1 free: 95273 MB
    node distances:
    node   0   1
      0:  10  21
      1:  21  10
    '''
    try:
        def parse_numactl(output):
            ret = dict(numa0={}, numa1={})
            output = output.split('\n')
            for line in output:
                if 'cpus' in line:
                    if 'node 0' in line:
                        line = line.split(':')[1]
                        ret['numa0']['cpu_num'] = len(line.split())
                    if 'node 1' in line:
                        line = line.split(':')[1]
                        ret['numa1']['cpu_num'] = len(line.split())
                if 'size' in line:
                    if 'node 0' in line:
                        ret['numa0']['mem_size'] = line.split(':', 1)[-1].strip()
                    if 'node 1' in line:
                        ret['numa1']['mem_size'] = line.split(':', 1)[-1].strip()
            return ret

        r = sh.run("numactl -H")
        return parse_numactl(r)
    except Exception as e:
        return {}


def get_lightfield(numa):
    '''
    VPD output
    ----------
    when lightfield exist and its version above 3xx, 34x:
    "Read parameters:    02 01 10 29 18 10 29 02 ae 0a 01 18 03 ff ff ff 01 18 10 22 "

    Otherwise it is empty and to err stream we get
    "lf_pci_dev_init failed: found no device
    lf_pci_dev_init failed"
    '''
    try:
        r = sh.run("/root/inaugurator/inaugurator/execs/VPD -r 20 -n %s" % str(numa)).strip()
        if not r:
            return 'VPD failed'
        header, registers = r.split(':', 1)
        return {header.strip(): registers.strip()}
    except CalledProcessError as e:
        if 'no device' in e.output:
            return {'errcode': e.returncode, 'error': 'found no device'}
        return {'errcode': e.returncode, 'error': e.output}
    except Exception as e:
        return {'error': e.message}


def programtool_output(numa_idx):
    try:
        r = sh.run("/root/inaugurator/inaugurator/execs/program_tool read_version -n %d" % int(numa_idx))
        if not r:
            return {}
        return json.loads(r)
    except:
        return {}


class HWinfo:
    def __init__(self):
        self.data = None

    def run(self, selftest_url=None):
        data = {
                "cpu": get_cpus(),
                "nvme_list": get_nvme_list(selftest_url), # runs mdev -s
                "fio": get_fio(),
                "fdatasync": get_fdatasync(),
                "lshw": get_lshw(),
                "ssd_per_numa": get_ssd_per_numa(),
                "nvdimm": get_nvdimm(),
                "loaded_nvme_dev": get_loaded_nvme_devices(),
                "numactl": numa_mem(),
                "lightfield": {
                    "numa0": get_lightfield(0),
                    "numa1": get_lightfield(1),
                    "lspci": get_lspci_lf(),
                    "programtool": {"numa0": programtool_output(0), "numa1": programtool_output(1)}
                    },
                }
        return data

if __name__ == '__main__':
    import requests

    with open('/destRoot/hwinfo_defaults', 'r') as f:
        defaults = json.load(f)

    try:
        self_test_data = HWinfo().run(defaults['url'])

        msg = dict(info=self_test_data,
                   mac=defaults['mac'],
                   ip=defaults['ip'],
                   id=defaults['id']
                   )
        url = "http://{}/{}/".format(defaults['url'], msg['id'])

        requests.post(url, json=msg)
    except Exception as e:
        print("error")