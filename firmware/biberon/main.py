"""
Base de Biberón (Pico W #4) — MicroPython.

RF15 / RF37  Celda HX711 (en gramos) + termómetro IR MLX90614 (GY-906) + nivel batería.
             Detecta colocación del biberón cuando la masa estable es >= 20.0 g y
             emite `event: bottle_placed` (con `mass_g`, `temp_c`, `battery_pct`).
RF16 / RF17  Evaluación de temperatura segura (35.0 - 38.5 °C) y cálculo de volumen ingerido
             (ml = (m_inicial - m_final) / 1.03) delegados al backend C#.
Telemetría por minuto: `mass_g`, `temp_c`, `battery_pct`.
"""

from common.device_runtime import DeviceNode, run
from common.hal import (
    IS_MICROPYTHON,
    BatteryAdcAdapter,
    Hx711LoadCellAdapter,
    Mlx90614IrThermometerAdapter,
    TemperatureHumiditySensorAdapter,
    handle_scale_command,
    load_scale_calibration,
    ticks_diff,
    ticks_ms,
)
from common.pins import BIBERON_PINS

MIN_BOTTLE_PLACED_G = 20.0
TELEMETRY_INTERVAL_MS = 5000  # Maqueta: cada 5 s (antes 60 s) para ver el peso casi en vivo
HYSTERESIS_REMOVED_G = 8.0
CALIBRATION_FILE = "calib_biberon.json"  # tara/factor guardados desde la web (tienen prioridad sobre pins.py)


class Dht22TempAdapter:
    """
    Maqueta: DHT22 en lugar del GY-906. Mide la temperatura del aire junto al biberón
    (no la del líquido). El DHT22 necesita 2 s entre lecturas: se guarda la última.
    TODO-HW: pegar el sensor al biberón para que la lectura se acerque a la del líquido.
    """

    MIN_INTERVAL_MS = 2000

    def __init__(self, dht_pin):
        """Usa el adaptador DHT22 de la central y guarda la última lectura válida."""
        self._sensor = TemperatureHumiditySensorAdapter("DHT22", 0, 0, 0, dht_pin)
        self._last_c = None
        self._last_ms = None

    def inject_mock_temp_c(self, temp_c):
        """Fija la temperatura simulada (°C) para pruebas en PC."""
        self._sensor.inject_mock_reading(temp_c, 50.0)
        self._last_ms = None

    def read_object_temp_c(self):
        """Devuelve la temperatura en °C (o None si nunca se pudo leer)."""
        now = ticks_ms()
        if self._last_ms is None or ticks_diff(now, self._last_ms) >= self.MIN_INTERVAL_MS:
            self._last_ms = now
            reading = self._sensor.read()
            if reading is not None:
                self._last_c = reading[0]
        return self._last_c


class BiberonNode(DeviceNode):
    device_type = "biberon"
    tick_interval_ms = 500  # 2 Hz

    def __init__(self, buffer=None, clock=None):
        DeviceNode.__init__(self, buffer, clock)
        p = BIBERON_PINS
        self.load_cell = Hx711LoadCellAdapter(
            p["HX711_DT"], p["HX711_SCK"],
            p.get("HX711_OFFSET", 0), p.get("HX711_COUNTS_PER_KG", 420000.0),
        )
        load_scale_calibration(self.load_cell, CALIBRATION_FILE)
        if p.get("TEMP_SENSOR", "MLX90614") == "DHT22":
            self.ir_temp = Dht22TempAdapter(p["DHT_PIN"])
        else:
            self.ir_temp = Mlx90614IrThermometerAdapter(
                p["I2C_ID"], p["I2C_SDA"], p["I2C_SCL"], p["MLX90614_ADDR"]
            )
        # Sin pin de batería (alimentado por USB) no se mide: se reporta 100 %.
        self.battery_adc = BatteryAdcAdapter(p["BATTERY_ADC"]) if p.get("BATTERY_ADC") is not None else None

        self.bottle_present = False
        self._minute_start_ms = None
        self._mass_samples = []
        self._temp_samples = []

    def _battery_pct(self):
        """Porcentaje de batería; 100 si el nodo va por USB sin divisor."""
        if self.battery_adc is None:
            return 100
        return self.battery_adc.read_battery_pct()

    def handle_command(self, cmd, params):
        """Tara y calibración de la base desde la web (`scale_tare`, `scale_calibrate`)."""
        result = handle_scale_command(self.load_cell, cmd, params, CALIBRATION_FILE)
        if result is not None:
            return result
        return False, "unknown_cmd"

    def heartbeat_data(self):
        data = DeviceNode.heartbeat_data(self)
        data["battery_pct"] = self._battery_pct()
        return data

    def tick(self, now_ms=None):
        now_ms = ticks_ms() if now_ms is None else now_ms
        if self._minute_start_ms is None:
            self._minute_start_ms = now_ms

        kg = self.load_cell.read_kg(samples=3)  # mediana de 3 lecturas: menos ruido
        mass_g = round(kg * 1000.0, 1) if kg is not None else 0.0
        temp_c = self.ir_temp.read_object_temp_c()
        temp_c = round(temp_c, 1) if temp_c is not None else 25.0
        battery = self._battery_pct()

        self._mass_samples.append(mass_g)
        self._temp_samples.append(temp_c)

        # Detección de colocación de biberón (RF37: >= 20.0 g)
        if not self.bottle_present and mass_g >= MIN_BOTTLE_PLACED_G:
            self.bottle_present = True
            self.emit_event(
                "bottle_placed",
                mass_g=mass_g,
                temp_c=temp_c,
                battery_pct=battery,
            )
        elif self.bottle_present and mass_g < HYSTERESIS_REMOVED_G:
            self.bottle_present = False

        # Telemetría cada TELEMETRY_INTERVAL_MS (5 s en la maqueta)
        if ticks_diff(now_ms, self._minute_start_ms) >= TELEMETRY_INTERVAL_MS:
            self._minute_start_ms = now_ms
            avg_m = round(sum(self._mass_samples) / len(self._mass_samples), 1) if self._mass_samples else mass_g
            avg_t = round(sum(self._temp_samples) / len(self._temp_samples), 1) if self._temp_samples else temp_c
            self.emit_telemetry({
                "mass_g": avg_m,
                "temp_c": avg_t,
                "battery_pct": battery,
            })
            self._mass_samples = []
            self._temp_samples = []


if IS_MICROPYTHON:
    import secrets  # type: ignore  # noqa: E402

    run(BiberonNode(), secrets)
