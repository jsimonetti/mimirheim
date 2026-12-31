"""The list of all device types.

``DEVICE_CLASSES`` is the full set that ``tests/unit/test_device_type_lists.py``
compares every other list of device types with. The type checker verifies here
that each class implements the device contract.

This module does not create devices. ``build_and_solve`` does.
"""

from mimirheim.devices.battery import Battery
from mimirheim.devices.combi_heat_pump import CombiHeatPumpDevice
from mimirheim.devices.contract import Device
from mimirheim.devices.deferrable_load import DeferrableLoad
from mimirheim.devices.ev import EvDevice
from mimirheim.devices.hybrid_inverter import HybridInverterDevice
from mimirheim.devices.pv import PvDevice
from mimirheim.devices.space_heating import SpaceHeatingDevice
from mimirheim.devices.static_load import StaticLoad
from mimirheim.devices.thermal_boiler import ThermalBoilerDevice

# The section of ``MimirheimConfig`` that holds the devices, and their class.
# The order is that of the solver model. Another order can make the solver
# return another of several equally good schedules.
# This is a call and not a dict display, because mypy does not compare the entries
# of a display with a Protocol once there are two or more.
DEVICE_CLASSES = dict[str, type[Device]](
    batteries=Battery,
    pv_arrays=PvDevice,
    ev_chargers=EvDevice,
    deferrable_loads=DeferrableLoad,
    static_loads=StaticLoad,
    hybrid_inverters=HybridInverterDevice,
    thermal_boilers=ThermalBoilerDevice,
    space_heating_hps=SpaceHeatingDevice,
    combi_heat_pumps=CombiHeatPumpDevice,
)
