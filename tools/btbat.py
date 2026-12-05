"""只读：枚举 BTHLE 设备并读取 Windows 缓存的蓝牙电量属性。
属性键 = {104EA319-6EE2-4701-BD47-8DDBF425BBE5} / 2（DEVPKEY_Bluetooth_Battery）。"""
import ctypes
import ctypes.wintypes as wt

setupapi = ctypes.WinDLL("setupapi.dll")


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("ClassGuid", GUID),
                ("DevInst", wt.DWORD), ("Reserved", ctypes.c_void_p)]


BATT_KEY = DEVPROPKEY(GUID(0x104EA319, 0x6EE2, 0x4701,
                           (ctypes.c_ubyte * 8)(0xBD, 0x47, 0x8D, 0xDB,
                                                0xF4, 0x25, 0xBB, 0xE5)), 2)

DIGCF_PRESENT, DIGCF_ALLCLASSES = 0x02, 0x04
DEVPROP_TYPE_BYTE = 0x11


def main():
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiGetClassDevsW.argtypes = (ctypes.POINTER(GUID), wt.LPCWSTR,
                                              wt.HWND, wt.DWORD)
    setupapi.SetupDiEnumDeviceInfo.restype = wt.BOOL
    setupapi.SetupDiEnumDeviceInfo.argtypes = (ctypes.c_void_p, wt.DWORD,
                                               ctypes.POINTER(SP_DEVINFO_DATA))
    setupapi.SetupDiGetDeviceInstanceIdW.restype = wt.BOOL
    setupapi.SetupDiGetDeviceInstanceIdW.argtypes = (ctypes.c_void_p,
                                                     ctypes.POINTER(SP_DEVINFO_DATA),
                                                     wt.LPWSTR, wt.DWORD,
                                                     ctypes.POINTER(wt.DWORD))
    setupapi.SetupDiGetDevicePropertyW.restype = wt.BOOL
    setupapi.SetupDiGetDevicePropertyW.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
        ctypes.POINTER(DEVPROPKEY), ctypes.POINTER(wt.DWORD),
        ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.DWORD)
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = (ctypes.c_void_p,)

    set_ = setupapi.SetupDiGetClassDevsW(None, "BTHLE", None,
                                         DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if not set_ or set_ == ctypes.c_void_p(-1).value:
        print("枚举失败")
        return
    idx = 0
    n = 0
    while True:
        dev = SP_DEVINFO_DATA()
        dev.cbSize = ctypes.sizeof(dev)
        if not setupapi.SetupDiEnumDeviceInfo(set_, idx, ctypes.byref(dev)):
            break
        idx += 1
        iid = ctypes.create_unicode_buffer(512)
        need = wt.DWORD(0)
        setupapi.SetupDiGetDeviceInstanceIdW(set_, ctypes.byref(dev), iid, 512,
                                             ctypes.byref(need))
        pct = ctypes.c_ubyte(0)
        typ = wt.DWORD(0)
        size = wt.DWORD(0)
        ok = setupapi.SetupDiGetDevicePropertyW(set_, ctypes.byref(dev),
                                                ctypes.byref(BATT_KEY),
                                                ctypes.byref(typ),
                                                ctypes.byref(pct), 1,
                                                ctypes.byref(size), 0)
        n += 1
        if ok:
            print("%s\n    电量=%d%% (type=0x%X)" % (iid.value, pct.value, typ.value))
        else:
            print("%s\n    (无电量属性)" % iid.value)
    print("BTHLE 设备共 %d 个" % n)
    setupapi.SetupDiDestroyDeviceInfoList(set_)


if __name__ == "__main__":
    main()
