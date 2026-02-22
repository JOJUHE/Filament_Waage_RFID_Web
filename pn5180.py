# =========================================================
# PN5180 – MicroPython Treiber fuer ESP32-S3
# ISO 15693 (NFC-V) fuer ICODE SLIX / SLIX2 Tags
#
# Pinbelegung:
#   MOSI  = GPIO 35
#   MISO  = GPIO 37
#   SCK   = GPIO 36
#   NSS   = GPIO 10  (Chip Select, aktiv LOW)
#   BUSY  = GPIO 38  (HIGH = beschaeftigt)
#   RST   = GPIO 39
#   VCC   = 3.3V     (Logik)
#   ANT   = 5V       (HF-Antenne)
#   GND   = GND
# =========================================================

from machine import Pin, SPI
import utime

class PN5180:
    # Befehle
    CMD_WRITE_REGISTER          = 0x00
    CMD_WRITE_REGISTER_OR_MASK  = 0x01
    CMD_WRITE_REGISTER_AND_MASK = 0x02
    CMD_READ_REGISTER           = 0x04
    CMD_READ_EEPROM             = 0x07
    CMD_SEND_DATA               = 0x09
    CMD_READ_DATA               = 0x0A
    CMD_SWITCH_MODE             = 0x11
    CMD_LOAD_RF_CONFIG          = 0x11
    CMD_RF_ON                   = 0x16
    CMD_RF_OFF                  = 0x17

    # Register
    REG_SYSTEM_CONFIG          = 0x00
    REG_IRQ_ENABLE             = 0x01
    REG_IRQ_STATUS             = 0x02
    REG_IRQ_CLEAR              = 0x03
    REG_TRANSCEIVE_CONTROL     = 0x04
    REG_TIMER1_RELOAD          = 0x0C
    REG_TIMER1_CONFIG          = 0x0F
    REG_RX_WAIT_CONFIG         = 0x11
    REG_CRC_RX_CONFIG          = 0x12
    REG_RX_STATUS              = 0x13
    REG_TX_UNDERSHOOT_CONFIG   = 0x16
    REG_TX_OVERSHOOT_CONFIG    = 0x17
    REG_TX_DATA_MOD            = 0x18
    REG_TX_WAIT_CONFIG         = 0x19
    REG_TX_CONFIG              = 0x1A
    REG_CRC_TX_CONFIG          = 0x1B
    REG_SIGPRO_CONFIG          = 0x1C
    REG_RF_STATUS              = 0x1D
    REG_AGC_VALUE              = 0x1E
    REG_RF_CONTROL             = 0x1F
    REG_SYSTEM_STATUS          = 0x24
    REG_TEMP_CONTROL           = 0x25

    # ISO 15693 Flags
    ISO15693_REQ_FLAG_DATARATE    = 0x02
    ISO15693_REQ_FLAG_INVENTORY   = 0x04
    ISO15693_REQ_FLAG_SELECTED    = 0x10
    ISO15693_REQ_FLAG_ADDRESS     = 0x20
    ISO15693_REQ_FLAG_OPTION      = 0x40

    # ISO 15693 Kommandos
    ISO15693_CMD_INVENTORY        = 0x01
    ISO15693_CMD_READ_SINGLE      = 0x20
    ISO15693_CMD_WRITE_SINGLE     = 0x21
    ISO15693_CMD_READ_MULTIPLE    = 0x23
    ISO15693_CMD_WRITE_MULTIPLE   = 0x24
    ISO15693_CMD_GET_SYSTEM_INFO  = 0x2B

    OK         = 0
    ERR        = 1
    NOTAG      = 2
    TIMEOUT    = 3

    def __init__(self, mosi=35, miso=37, sck=36, nss=10, busy=38, rst=39):
        self.nss  = Pin(nss,  Pin.OUT, value=1)
        self.busy = Pin(busy, Pin.IN)
        self.rst  = Pin(rst,  Pin.OUT, value=1)

        self.spi = SPI(1,
                       baudrate=5_000_000,
                       polarity=0,
                       phase=0,
                       sck=Pin(sck),
                       mosi=Pin(mosi),
                       miso=Pin(miso))
        self._reset()
        self._init_rf_iso15693()
        print("[PN5180] Initialisiert – ISO 15693 bereit")

    def _wait_busy(self, timeout_ms=500):
        end = utime.ticks_ms() + timeout_ms
        while self.busy.value():
            if utime.ticks_ms() > end:
                print("[PN5180] BUSY Timeout!")
                return False
            utime.sleep_us(50)
        return True

    def _spi_send(self, data):
        self._wait_busy()
        self.nss.value(0)
        utime.sleep_us(2)
        self.spi.write(bytearray(data))
        utime.sleep_us(2)
        self.nss.value(1)
        utime.sleep_us(10)

    def _spi_transfer(self, send, recv_len):
        self._wait_busy()
        self.nss.value(0)
        utime.sleep_us(2)
        self.spi.write(bytearray(send))
        utime.sleep_us(2)
        buf = bytearray(recv_len)
        self.spi.readinto(buf)
        utime.sleep_us(2)
        self.nss.value(1)
        utime.sleep_us(10)
        return buf

    def _write_reg(self, reg, value):
        data = [self.CMD_WRITE_REGISTER, reg,
                value & 0xFF, (value >> 8) & 0xFF,
                (value >> 16) & 0xFF, (value >> 24) & 0xFF]
        self._spi_send(data)

    def _write_reg_or(self, reg, mask):
        data = [self.CMD_WRITE_REGISTER_OR_MASK, reg,
                mask & 0xFF, (mask >> 8) & 0xFF,
                (mask >> 16) & 0xFF, (mask >> 24) & 0xFF]
        self._spi_send(data)

    def _write_reg_and(self, reg, mask):
        data = [self.CMD_WRITE_REGISTER_AND_MASK, reg,
                mask & 0xFF, (mask >> 8) & 0xFF,
                (mask >> 16) & 0xFF, (mask >> 24) & 0xFF]
        self._spi_send(data)

    def _read_reg(self, reg):
        buf = self._spi_transfer([self.CMD_READ_REGISTER, reg], 4)
        return buf[0] | (buf[1] << 8) | (buf[2] << 16) | (buf[3] << 24)

    def _read_irq(self):
        return self._read_reg(self.REG_IRQ_STATUS)

    def _clear_irq(self, mask=0xFFFFFFFF):
        self._write_reg(self.REG_IRQ_CLEAR, mask)

    def _reset(self):
        self.rst.value(0)
        utime.sleep_ms(10)
        self.rst.value(1)
        utime.sleep_ms(50)
        self._clear_irq()
        print("[PN5180] Reset OK")

    def _init_rf_iso15693(self):
        # Lade RF-Konfiguration fuer ISO15693 (config index 0x0D = ISO15693 ASK100)
        self._spi_send([0x11, 0x0D, 0x00])  # LOAD_RF_CONFIG: TX=0x0D, RX=0x80|0x0D
        utime.sleep_ms(10)
        # RF einschalten
        self._spi_send([self.CMD_RF_ON])
        utime.sleep_ms(5)

    def _send_iso15693(self, flags, command, data=None):
        payload = [flags, command]
        if data:
            payload += list(data)
        send = [self.CMD_SEND_DATA, 0x00] + payload
        self._clear_irq()
        self._spi_send(send)

        # Warten auf TX-Ende oder RX-Daten (IRQ Bit 4 = RxIrq, Bit 2 = TxIrq)
        end = utime.ticks_ms() + 300
        while True:
            irq = self._read_irq()
            if irq & 0x10:  # RX fertig
                break
            if irq & 0x04 and not (irq & 0x10):  # TX fertig, kein RX
                utime.sleep_ms(2)
                irq = self._read_irq()
                if not (irq & 0x10):
                    return self.NOTAG, None
                break
            if utime.ticks_ms() > end:
                return self.TIMEOUT, None
            utime.sleep_ms(1)

        # Empfangene Bytes lesen
        rx_status = self._read_reg(self.REG_RX_STATUS)
        rx_len = rx_status & 0x1FF
        if rx_len == 0:
            return self.NOTAG, None

        buf = self._spi_transfer([self.CMD_READ_DATA, 0x00], rx_len)
        if buf[0] & 0x01:  # Fehler-Flag im Response
            return self.ERR, None
        return self.OK, list(buf[1:])  # erstes Byte = Flags, rest = Daten

    def inventory(self):
        """Sucht einen ISO15693 Tag im Feld. Gibt (status, uid_8bytes) zurueck."""
        flags = self.ISO15693_REQ_FLAG_DATARATE | self.ISO15693_REQ_FLAG_INVENTORY
        status, data = self._send_iso15693(flags, self.ISO15693_CMD_INVENTORY, [0x00, 0x00])
        if status == self.OK and data and len(data) >= 9:
            # DSFID (1 Byte) + UID (8 Byte)
            uid = data[1:9]
            return self.OK, uid
        return status, None

    def read_block(self, uid, block_num):
        """Liest einen einzelnen Block (4 Byte) vom Tag."""
        flags = (self.ISO15693_REQ_FLAG_DATARATE |
                 self.ISO15693_REQ_FLAG_ADDRESS)
        status, data = self._send_iso15693(
            flags, self.ISO15693_CMD_READ_SINGLE,
            list(uid) + [block_num])
        if status == self.OK and data:
            return self.OK, data[:4]
        return status, None

    def write_block(self, uid, block_num, data4):
        """Schreibt 4 Byte in einen Block."""
        flags = (self.ISO15693_REQ_FLAG_DATARATE |
                 self.ISO15693_REQ_FLAG_ADDRESS |
                 self.ISO15693_REQ_FLAG_OPTION)
        status, resp = self._send_iso15693(
            flags, self.ISO15693_CMD_WRITE_SINGLE,
            list(uid) + [block_num] + list(data4[:4]))
        return status == self.OK

    def read_blocks(self, uid, start_block, count):
        """Liest mehrere Bloecke am Stueck (READ_MULTIPLE_BLOCK)."""
        flags = (self.ISO15693_REQ_FLAG_DATARATE |
                 self.ISO15693_REQ_FLAG_ADDRESS)
        status, data = self._send_iso15693(
            flags, self.ISO15693_CMD_READ_MULTIPLE,
            list(uid) + [start_block, count - 1])
        if status == self.OK and data:
            return self.OK, data
        return status, None

    def get_system_info(self, uid):
        """Liest Tag-Informationen (Groesse, etc.)."""
        flags = (self.ISO15693_REQ_FLAG_DATARATE |
                 self.ISO15693_REQ_FLAG_ADDRESS)
        status, data = self._send_iso15693(
            flags, self.ISO15693_CMD_GET_SYSTEM_INFO,
            list(uid))
        return status, data

    def is_present(self):
        """Schnellcheck ob ein Tag im Feld ist."""
        status, _ = self.inventory()
        return status == self.OK

    def rf_off(self):
        self._spi_send([self.CMD_RF_OFF])

    def rf_on(self):
        self._spi_send([self.CMD_RF_ON])
        utime.sleep_ms(5)
