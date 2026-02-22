# =========================================================
# OpenPrintTag – CBOR + NDEF Codec fuer MicroPython
# Spezifikation: https://specs.openprinttag.org
#
# Dateiformat auf ICODE SLIX / SLIX2 Tags:
#   NDEF TLV (Type-Length-Value) in Block-Speicher
#   Payload: CBOR-kodiertes Dict mit Integer-Keys
#
# CBOR Integer-Key Mapping (OpenPrintTag Spec):
#   1  = version          (uint)
#   2  = brand            (tstr)
#   3  = material_class   (uint: 0=FFF, 1=SLA)
#   4  = material_type    (uint: 0=PLA,1=PETG,2=ABS,3=ASA,4=TPU,5=PA,...)
#   5  = color            (tstr, hex RGB z.B. "#FF0000")
#   6  = color_name       (tstr)
#   7  = weight           (uint, Gramm)
#   8  = diameter         (float, mm)
#   9  = nozzle_temp_min  (uint, C)
#   10 = nozzle_temp_max  (uint, C)
#   11 = bed_temp_min     (uint, C)
#   12 = bed_temp_max     (uint, C)
#   13 = length           (uint, Meter)
#   14 = manufacturer_url (tstr)
#   20 = consumed_weight  (uint, Gramm) -- live/schreibbar
#   21 = consumed_length  (float, Meter) -- live/schreibbar
#   22 = last_updated     (uint, Unix Timestamp)
# =========================================================

# ---- Material-Typ Enum ----
MATERIAL_TYPES = {
    0:  "PLA",
    1:  "PETG",
    2:  "ABS",
    3:  "ASA",
    4:  "TPU",
    5:  "PA",
    6:  "PC",
    7:  "PLA-CF",
    8:  "PETG-CF",
    9:  "ABS-CF",
    10: "PA-CF",
    11: "PVA",
    12: "HIPS",
    13: "Flex",
    14: "Sonstiges",
}
MATERIAL_TYPE_IDS = {v: k for k, v in MATERIAL_TYPES.items()}

MATERIAL_CLASS_FFF = 0
MATERIAL_CLASS_SLA = 1

# =========================================================
# MINI CBOR ENCODER (nur was OPT braucht)
# =========================================================

def _cbor_encode_uint(value):
    if value <= 0x17:
        return bytes([value])
    elif value <= 0xFF:
        return bytes([0x18, value])
    elif value <= 0xFFFF:
        return bytes([0x19, (value >> 8) & 0xFF, value & 0xFF])
    elif value <= 0xFFFFFFFF:
        return bytes([0x1A,
                      (value >> 24) & 0xFF, (value >> 16) & 0xFF,
                      (value >> 8)  & 0xFF,  value & 0xFF])
    else:
        return bytes([0x1B,
                      (value >> 56) & 0xFF, (value >> 48) & 0xFF,
                      (value >> 40) & 0xFF, (value >> 32) & 0xFF,
                      (value >> 24) & 0xFF, (value >> 16) & 0xFF,
                      (value >> 8)  & 0xFF,  value & 0xFF])

def _cbor_encode_int(value):
    if value >= 0:
        return _cbor_encode_uint(value)
    neg = (-1 - value)
    enc = _cbor_encode_uint(neg)
    return bytes([enc[0] | 0x20]) + enc[1:]

def _cbor_encode_float(value):
    import ustruct
    raw = ustruct.pack(">f", value)
    return bytes([0xFA]) + raw

def _cbor_encode_str(s):
    b = s.encode("utf-8")
    length = len(b)
    if length <= 0x17:
        return bytes([0x60 | length]) + b
    elif length <= 0xFF:
        return bytes([0x78, length]) + b
    else:
        return bytes([0x79, (length >> 8) & 0xFF, length & 0xFF]) + b

def _cbor_encode_map(d):
    n = len(d)
    if n <= 0x17:
        header = bytes([0xA0 | n])
    elif n <= 0xFF:
        header = bytes([0xB8, n])
    else:
        header = bytes([0xB9, (n >> 8) & 0xFF, n & 0xFF])
    body = b""
    for k, v in d.items():
        body += _cbor_encode_item(k)
        body += _cbor_encode_item(v)
    return header + body

def _cbor_encode_item(v):
    if isinstance(v, bool):
        return bytes([0xF5 if v else 0xF4])
    elif isinstance(v, int):
        return _cbor_encode_int(v)
    elif isinstance(v, float):
        return _cbor_encode_float(v)
    elif isinstance(v, str):
        return _cbor_encode_str(v)
    elif isinstance(v, dict):
        return _cbor_encode_map(v)
    elif isinstance(v, (list, tuple)):
        n = len(v)
        header = bytes([0x80 | n]) if n <= 0x17 else bytes([0x98, n])
        return header + b"".join(_cbor_encode_item(i) for i in v)
    elif v is None:
        return bytes([0xF6])
    raise ValueError("CBOR: unbekannter Typ: " + str(type(v)))

def cbor_encode(d):
    return _cbor_encode_map(d)

# =========================================================
# MINI CBOR DECODER
# =========================================================

class _CborReader:
    def __init__(self, data):
        self.data = data
        self.pos  = 0

    def read(self, n):
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def read_byte(self):
        b = self.data[self.pos]
        self.pos += 1
        return b

    def decode(self):
        b = self.read_byte()
        major = (b >> 5) & 0x07
        info  = b & 0x1F

        if major == 0:   # uint
            return self._read_uint(info)
        elif major == 1: # neg int
            return -1 - self._read_uint(info)
        elif major == 2: # bytes
            n = self._read_uint(info)
            return self.read(n)
        elif major == 3: # text
            n = self._read_uint(info)
            return self.read(n).decode("utf-8", "ignore")
        elif major == 4: # array
            if info == 31: # indefinite
                arr = []
                while True:
                    nb = self.data[self.pos]
                    if nb == 0xFF:
                        self.pos += 1
                        break
                    arr.append(self.decode())
                return arr
            n = self._read_uint(info)
            return [self.decode() for _ in range(n)]
        elif major == 5: # map
            if info == 31: # indefinite
                d = {}
                while True:
                    nb = self.data[self.pos]
                    if nb == 0xFF:
                        self.pos += 1
                        break
                    k = self.decode()
                    d[k] = self.decode()
                return d
            n = self._read_uint(info)
            return {self.decode(): self.decode() for _ in range(n)}
        elif major == 7: # float/simple
            if info == 20: return False
            if info == 21: return True
            if info == 22: return None
            if info == 26: # float32
                import ustruct
                raw = self.read(4)
                return ustruct.unpack(">f", raw)[0]
            if info == 27: # float64
                import ustruct
                raw = self.read(8)
                return ustruct.unpack(">d", raw)[0]
        raise ValueError("CBOR: unbekanntes Byte 0x{:02X}".format(b))

    def _read_uint(self, info):
        if info <= 23:
            return info
        elif info == 24:
            return self.read_byte()
        elif info == 25:
            b = self.read(2)
            return (b[0] << 8) | b[1]
        elif info == 26:
            b = self.read(4)
            return (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]
        elif info == 27:
            b = self.read(8)
            v = 0
            for byte in b:
                v = (v << 8) | byte
            return v
        raise ValueError("CBOR uint: unbekannter info: " + str(info))

def cbor_decode(data):
    return _CborReader(bytes(data)).decode()

# =========================================================
# NDEF TLV Wrapper (ISO 15693 / ICODE SLIX Speicher)
# Jeder Block = 4 Byte, User-Speicher ab Block 0
# TLV: 0x03 L V ... 0xFE
# =========================================================

NDEF_MIME_TYPE = "application/vnd.openprinttag"

def ndef_wrap(payload_bytes):
    """Verpackt CBOR-Payload in einen NDEF Record + TLV."""
    mime  = NDEF_MIME_TYPE.encode()
    mb    = 0x80  # Message Begin
    me    = 0x40  # Message End
    sr    = 0x10  # Short Record (payload <= 255)
    tnf   = 0x02  # MIME Type

    flags = mb | me | sr | tnf
    type_len    = len(mime)
    payload_len = len(payload_bytes)

    record = bytes([flags, type_len, payload_len]) + mime + payload_bytes

    rec_len = len(record)
    if rec_len <= 0xFE:
        tlv = bytes([0x03, rec_len]) + record + bytes([0xFE])
    else:
        tlv = (bytes([0x03, 0xFF,
                      (rec_len >> 8) & 0xFF, rec_len & 0xFF])
               + record + bytes([0xFE]))
    return tlv

def ndef_unwrap(tlv_bytes):
    """Extrahiert CBOR-Payload aus NDEF TLV."""
    data = bytes(tlv_bytes)
    pos = 0
    while pos < len(data):
        t = data[pos]; pos += 1
        if t == 0x00:  # NULL TLV
            continue
        if t == 0xFE:  # Terminator
            break
        if t == 0x03:  # NDEF
            if data[pos] == 0xFF:  # 3-Byte Laenge
                pos += 1
                length = (data[pos] << 8) | data[pos+1]
                pos += 2
            else:
                length = data[pos]; pos += 1
            ndef_record = data[pos:pos+length]
            pos += length
            # NDEF Record parsen
            flags = ndef_record[0]
            type_len    = ndef_record[1]
            if flags & 0x10:  # Short Record
                payload_len = ndef_record[2]
                hdr_len = 3
            else:
                payload_len = ((ndef_record[2] << 24) | (ndef_record[3] << 16) |
                               (ndef_record[4] << 8)  |  ndef_record[5])
                hdr_len = 6
            # mime_type lesen
            mime = ndef_record[hdr_len:hdr_len+type_len].decode("utf-8","ignore")
            payload = ndef_record[hdr_len+type_len:hdr_len+type_len+payload_len]
            return mime, bytes(payload)
        else:  # unbekannter TLV, ueberspringen
            if data[pos] == 0xFF:
                pos += 1
                length = (data[pos] << 8) | data[pos+1]
                pos += 2
            else:
                length = data[pos]; pos += 1
            pos += length
    return None, None

# =========================================================
# OpenPrintTag High-Level API
# =========================================================

def pack(tag_dict):
    """
    Konvertiert ein Python-Dict in OpenPrintTag-kompatible Bytes.
    tag_dict Keys: brand, material, color, color_name, weight,
                   diameter, nozzle_min, nozzle_max, bed_min, bed_max,
                   length, consumed_weight, consumed_length, manufacturer_url
    """
    cbor_map = {1: 1}  # version = 1

    if tag_dict.get("brand"):
        cbor_map[2] = str(tag_dict["brand"])
    if "material_class" in tag_dict:
        cbor_map[3] = int(tag_dict["material_class"])
    if tag_dict.get("material"):
        mat = tag_dict["material"]
        cbor_map[4] = MATERIAL_TYPE_IDS.get(mat, 14)
    if tag_dict.get("color"):
        cbor_map[5] = str(tag_dict["color"])
    if tag_dict.get("color_name"):
        cbor_map[6] = str(tag_dict["color_name"])
    if tag_dict.get("weight") is not None:
        cbor_map[7] = int(tag_dict["weight"])
    if tag_dict.get("diameter") is not None:
        cbor_map[8] = float(tag_dict["diameter"])
    if tag_dict.get("nozzle_min") is not None:
        cbor_map[9]  = int(tag_dict["nozzle_min"])
    if tag_dict.get("nozzle_max") is not None:
        cbor_map[10] = int(tag_dict["nozzle_max"])
    if tag_dict.get("bed_min") is not None:
        cbor_map[11] = int(tag_dict["bed_min"])
    if tag_dict.get("bed_max") is not None:
        cbor_map[12] = int(tag_dict["bed_max"])
    if tag_dict.get("length") is not None:
        cbor_map[13] = int(tag_dict["length"])
    if tag_dict.get("manufacturer_url"):
        cbor_map[14] = str(tag_dict["manufacturer_url"])
    if tag_dict.get("consumed_weight") is not None:
        cbor_map[20] = int(tag_dict["consumed_weight"])
    if tag_dict.get("consumed_length") is not None:
        cbor_map[21] = float(tag_dict["consumed_length"])

    cbor_data = cbor_encode(cbor_map)
    return ndef_wrap(cbor_data)

def unpack(raw_bytes):
    """
    Liest raw Bytes (TLV-Speicher des Tags) und gibt dict zurueck.
    """
    mime, payload = ndef_unwrap(raw_bytes)
    if payload is None:
        return None
    if mime and "openprinttag" not in mime.lower():
        print("[OPT] Warnung: unbekannter MIME-Typ:", mime)

    cbor_map = cbor_decode(payload)
    if not isinstance(cbor_map, dict):
        return None

    mat_id = cbor_map.get(4, 14)
    result = {
        "version":          cbor_map.get(1, 1),
        "brand":            cbor_map.get(2, ""),
        "material_class":   cbor_map.get(3, 0),
        "material":         MATERIAL_TYPES.get(mat_id, "Sonstiges"),
        "color":            cbor_map.get(5, ""),
        "color_name":       cbor_map.get(6, ""),
        "weight":           cbor_map.get(7, 0),
        "diameter":         cbor_map.get(8, 1.75),
        "nozzle_min":       cbor_map.get(9,  200),
        "nozzle_max":       cbor_map.get(10, 220),
        "bed_min":          cbor_map.get(11, 50),
        "bed_max":          cbor_map.get(12, 60),
        "length":           cbor_map.get(13, 0),
        "manufacturer_url": cbor_map.get(14, ""),
        "consumed_weight":  cbor_map.get(20, 0),
        "consumed_length":  cbor_map.get(21, 0.0),
    }
    result["remaining_weight"] = max(0, result["weight"] - result["consumed_weight"])
    return result

# =========================================================
# ISO 15693 Tag Lese/Schreib-Hilfsfunktionen
# =========================================================

BLOCKS_NEEDED_SLIX  = 28   # 112 Byte / 4 = 28 Bloecke (SLIX)
BLOCKS_NEEDED_SLIX2 = 80   # 320 Byte / 4 = 80 Bloecke (SLIX2)

def read_tag(reader):
    """Liest einen OpenPrintTag vom PN5180. Gibt (uid, dict) zurueck."""
    status, uid = reader.inventory()
    if status != reader.OK or uid is None:
        return None, None

    print("[OPT] Tag gefunden, UID:", " ".join("{:02X}".format(b) for b in uid))

    # Versuche zuerst 28 Bloecke (SLIX), bei Fehler weniger
    raw = []
    for block in range(BLOCKS_NEEDED_SLIX):
        st, data = reader.read_block(uid, block)
        if st != reader.OK or data is None:
            break
        raw.extend(data)

    if len(raw) < 8:
        print("[OPT] Zu wenig Daten gelesen:", len(raw), "Bytes")
        return uid, None

    data_dict = unpack(raw)
    return uid, data_dict

def write_tag(reader, tag_dict):
    """
    Schreibt OpenPrintTag-Daten auf einen ICODE SLIX/SLIX2 Tag.
    Gibt True bei Erfolg zurueck.
    """
    status, uid = reader.inventory()
    if status != reader.OK or uid is None:
        print("[OPT] Kein Tag zum Schreiben gefunden")
        return False

    payload = pack(tag_dict)
    # Auf Bloeckgroesse (4 Byte) auffuellen
    if len(payload) % 4 != 0:
        payload += bytes(4 - (len(payload) % 4))

    blocks = len(payload) // 4
    print("[OPT] Schreibe {} Bytes ({} Bloecke)...".format(len(payload), blocks))

    for i in range(blocks):
        data4 = payload[i*4:(i+1)*4]
        ok = reader.write_block(uid, i, data4)
        if not ok:
            print("[OPT] Schreibfehler bei Block", i)
            return False

    print("[OPT] Erfolgreich geschrieben!")
    return True

def update_consumed(reader, consumed_weight_g, consumed_length_m=None):
    """
    Aktualisiert nur den verbrauchten Anteil auf dem Tag (schnell, kein Voll-Rewrite).
    Liest zuerst, aendert Felder 20+21, schreibt komplett neu.
    """
    uid, tag = read_tag(reader)
    if tag is None:
        return False
    tag["consumed_weight"] = int(consumed_weight_g)
    if consumed_length_m is not None:
        tag["consumed_length"] = float(consumed_length_m)
    return write_tag(reader, tag)
