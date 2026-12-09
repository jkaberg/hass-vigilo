"""Dump Retrofit routes and JSON field names from classes.dex files (stdlib only).

Usage: python3 -I tools/dex_annotations.py OUT.json CLASS_PREFIX classes.dex [classes2.dex ...]

Reads class, field, method and parameter annotations (Retrofit @GET/@POST/@Query/...,
Gson @SerializedName, Moshi @Json, kotlinx @SerialName) and generic signatures, so
API interfaces and their request/response models can be mapped without a decompiler.
"""

import json
import struct
import sys

VALUE_BYTE, VALUE_SHORT, VALUE_CHAR, VALUE_INT, VALUE_LONG = 0x00, 0x02, 0x03, 0x04, 0x06
VALUE_FLOAT, VALUE_DOUBLE, VALUE_METHOD_TYPE, VALUE_METHOD_HANDLE = 0x10, 0x11, 0x15, 0x16
VALUE_STRING, VALUE_TYPE, VALUE_FIELD, VALUE_METHOD, VALUE_ENUM = 0x17, 0x18, 0x19, 0x1A, 0x1B
VALUE_ARRAY, VALUE_ANNOTATION, VALUE_NULL, VALUE_BOOLEAN = 0x1C, 0x1D, 0x1E, 0x1F


class Dex:
    def __init__(self, data: bytes) -> None:
        self.d = data
        (si_size, si_off, ti_size, ti_off, pi_size, pi_off, fi_size, fi_off,
         mi_size, mi_off, cd_size, cd_off) = struct.unpack_from("<12I", data, 0x38)
        self.strings = [self._string(struct.unpack_from("<I", data, si_off + 4 * i)[0]) for i in range(si_size)]
        self.types = [self.strings[struct.unpack_from("<I", data, ti_off + 4 * i)[0]] for i in range(ti_size)]
        self.protos = [struct.unpack_from("<3I", data, pi_off + 12 * i) for i in range(pi_size)]
        self.fields = [struct.unpack_from("<HHI", data, fi_off + 8 * i) for i in range(fi_size)]
        self.methods = [struct.unpack_from("<HHI", data, mi_off + 8 * i) for i in range(mi_size)]
        self.class_defs = [struct.unpack_from("<8I", data, cd_off + 32 * i) for i in range(cd_size)]

    def uleb(self, off: int) -> tuple[int, int]:
        result = shift = 0
        while True:
            b = self.d[off]
            off += 1
            result |= (b & 0x7F) << shift
            if b < 0x80:
                return result, off
            shift += 7

    def _string(self, off: int) -> str:
        _n, off = self.uleb(off)
        end = self.d.index(0, off)
        return self.d[off:end].decode("utf-8", "replace")

    def proto_desc(self, idx: int) -> tuple[str, list[str]]:
        _shorty, ret, params_off = self.protos[idx]
        params = []
        if params_off:
            n = struct.unpack_from("<I", self.d, params_off)[0]
            params = [self.types[struct.unpack_from("<H", self.d, params_off + 4 + 2 * i)[0]] for i in range(n)]
        return self.types[ret], params

    def value(self, off: int):
        arg_type = self.d[off]
        off += 1
        vtype, varg = arg_type & 0x1F, arg_type >> 5
        if vtype in (VALUE_NULL,):
            return None, off
        if vtype == VALUE_BOOLEAN:
            return bool(varg), off
        if vtype == VALUE_ARRAY:
            n, off = self.uleb(off)
            out = []
            for _ in range(n):
                v, off = self.value(off)
                out.append(v)
            return out, off
        if vtype == VALUE_ANNOTATION:
            return self.annotation(off)
        size = varg + 1
        raw = int.from_bytes(self.d[off:off + size], "little")
        off += size
        if vtype == VALUE_STRING:
            return self.strings[raw], off
        if vtype == VALUE_TYPE:
            return self.types[raw], off
        if vtype in (VALUE_FIELD, VALUE_ENUM):
            _cls, _typ, name = self.fields[raw]
            return self.strings[name], off
        if vtype == VALUE_METHOD:
            return self.strings[self.methods[raw][2]], off
        return raw, off

    def annotation(self, off: int):
        type_idx, off = self.uleb(off)
        size, off = self.uleb(off)
        elements = {}
        for _ in range(size):
            name_idx, off = self.uleb(off)
            v, off = self.value(off)
            elements[self.strings[name_idx]] = v
        return {"type": self.types[type_idx], "values": elements}, off

    def annotation_set(self, off: int) -> list[dict]:
        if not off:
            return []
        n = struct.unpack_from("<I", self.d, off)[0]
        out = []
        for i in range(n):
            item = struct.unpack_from("<I", self.d, off + 4 + 4 * i)[0]
            visibility = self.d[item]
            ann, _ = self.annotation(item + 1)
            ann["visibility"] = visibility
            out.append(ann)
        return out


def short(anns: list[dict]) -> list:
    """Compact annotations: drop Kotlin metadata, flatten signatures."""
    out = []
    for a in anns:
        t = a["type"]
        if t in ("Lkotlin/Metadata;", "Ldalvik/annotation/MemberClasses;", "Ldalvik/annotation/EnclosingMethod;",
                 "Ldalvik/annotation/InnerClass;", "Ldalvik/annotation/EnclosingClass;",
                 "Ldalvik/annotation/SourceDebugExtension;", "Ldalvik/annotation/Throws;"):
            continue
        if t == "Ldalvik/annotation/Signature;":
            out.append({"signature": "".join(a["values"].get("value", []))})
            continue
        name = t.strip("L;").rsplit("/", 1)[-1]
        vals = a["values"]
        out.append({name: vals.get("value", vals) if list(vals) == ["value"] else vals} if vals else name)
    return out


# Width in 16-bit code units for each opcode (Dalvik formats), for walking bytecode.
WIDTH = [1] * 256
for ops, w in (
    ((0x02, 0x05, 0x08, 0x13, 0x15, 0x16, 0x19, 0x1A, 0x1C, 0x1F, 0x20, 0x22, 0x23, 0x29), 2),
    (tuple(range(0x2D, 0x3E)) + tuple(range(0x44, 0x6E)) + tuple(range(0x90, 0xB0)), 2),
    (tuple(range(0xD0, 0xE3)) + (0xFE, 0xFF), 2),
    ((0x03, 0x06, 0x09, 0x14, 0x17, 0x1B, 0x24, 0x25, 0x26, 0x2A, 0x2B, 0x2C), 3),
    (tuple(range(0x6E, 0x73)) + tuple(range(0x74, 0x79)) + (0xFC, 0xFD), 3),
    ((0x18,), 5),
    ((0xFA, 0xFB), 4),
):
    for op in ops:
        WIDTH[op] = w


def const_strings(dex: Dex, code_off: int) -> list[str]:
    insns_size = struct.unpack_from("<I", dex.d, code_off + 12)[0]
    base = code_off + 16
    out, pc = [], 0
    while pc < insns_size:
        unit = struct.unpack_from("<H", dex.d, base + 2 * pc)[0]
        op = unit & 0xFF
        if op == 0x00 and unit in (0x0100, 0x0200, 0x0300):
            size = struct.unpack_from("<H", dex.d, base + 2 * pc + 2)[0]
            if unit == 0x0100:
                pc += size * 2 + 4
            elif unit == 0x0200:
                pc += size * 4 + 2
            else:
                width = struct.unpack_from("<H", dex.d, base + 2 * pc + 2)[0]
                count = struct.unpack_from("<I", dex.d, base + 2 * pc + 4)[0]
                pc += (count * width + 1) // 2 + 4
            continue
        if op == 0x1A:
            out.append(dex.strings[struct.unpack_from("<H", dex.d, base + 2 * pc + 2)[0]])
        elif op == 0x1B:
            out.append(dex.strings[struct.unpack_from("<I", dex.d, base + 2 * pc + 2)[0]])
        pc += WIDTH[op]
    return out


def dump(dex: Dex, prefix: str) -> dict:
    classes = {}
    for cd in dex.class_defs:
        class_idx, _flags, super_idx, _ifaces, _src, ann_off, data_off, _static = cd
        name = dex.types[class_idx]
        if not name.startswith(prefix):
            continue
        sigs = {}
        route_anns: dict = {}
        json_names: dict = {}
        if ann_off:
            class_ann_off, fsize, msize, _psize = struct.unpack_from("<4I", dex.d, ann_off)
            p = ann_off + 16
            for _ in range(fsize):
                fidx, aoff = struct.unpack_from("<2I", dex.d, p)
                p += 8
                fname_ = dex.strings[dex.fields[fidx][2]]
                for a in short(dex.annotation_set(aoff)):
                    if isinstance(a, dict) and "signature" in a:
                        sigs[fname_] = a["signature"]
                    elif isinstance(a, dict) and len(a) == 1:
                        # A renamed @SerializedName("json") shows as {"x": "json"} or with alternates.
                        val = next(iter(a.values()))
                        if isinstance(val, str):
                            json_names[fname_] = val
                        elif isinstance(val, dict) and isinstance(val.get("value"), str):
                            json_names[fname_] = val["value"]
            for _ in range(msize):
                midx, aoff = struct.unpack_from("<2I", dex.d, p)
                p += 8
                anns = short(dex.annotation_set(aoff))
                if anns:
                    route_anns.setdefault(dex.strings[dex.methods[midx][2]], {})["ann"] = anns
            for _ in range(_psize):
                midx, aoff = struct.unpack_from("<2I", dex.d, p)
                p += 8
                n = struct.unpack_from("<I", dex.d, aoff)[0]
                plist = [short(dex.annotation_set(struct.unpack_from("<I", dex.d, aoff + 4 + 4 * i)[0])) for i in range(n)]
                if any(plist):
                    route_anns.setdefault(dex.strings[dex.methods[midx][2]], {})["params"] = plist
        entry = {"super": dex.types[super_idx] if super_idx != 0xFFFFFFFF else None}
        if route_anns:
            entry["method_annotations"] = route_anns
        if not data_off:
            classes[name] = entry
            continue
        off = data_off
        sizes = []
        for _ in range(4):
            v, off = dex.uleb(off)
            sizes.append(v)
        fields, idx, enum_consts = {}, 0, []
        for i in range(sizes[0] + sizes[1]):
            if i == sizes[0]:
                idx = 0
            diff, off = dex.uleb(off)
            _acc, off = dex.uleb(off)
            idx += diff
            _c, ftype, fname = dex.fields[idx]
            fn = dex.strings[fname]
            if i >= sizes[0]:
                fields[fn] = sigs.get(fn, dex.types[ftype])
            elif dex.types[ftype] == name:
                enum_consts.append(fn)
        methods, idx = {}, 0
        for i in range(sizes[2] + sizes[3]):
            if i == sizes[2]:
                idx = 0
            diff, off = dex.uleb(off)
            _acc, off = dex.uleb(off)
            code_off, off = dex.uleb(off)
            idx += diff
            if code_off:
                strs = const_strings(dex, code_off)
                if strs:
                    methods[dex.strings[dex.methods[idx][2]]] = strs
        if fields:
            entry["fields"] = fields
        if json_names:
            entry["json"] = json_names
        if enum_consts:
            entry["enum"] = enum_consts
        if methods:
            entry["strings"] = methods
        classes[name] = entry
    return classes


def main() -> None:
    out_path, prefix, *paths = sys.argv[1:]
    result = {}
    for path in paths:
        with open(path, "rb") as fh:
            result.update(dump(Dex(fh.read()), prefix))
    with open(out_path, "w") as fh:
        json.dump(result, fh, indent=1, ensure_ascii=False)
    print(f"{len(result)} classes -> {out_path}")


if __name__ == "__main__":
    main()
