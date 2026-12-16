"""Security, as small self-contained demonstrations (toy-sized, NOT for real use):
RSA with tiny primes, a stream cipher, hashes / MACs / salted passwords, and a stack-smashing model."""
import hashlib
import hmac
import os


# ---------------------------------------------------------------- asymmetric: RSA
class RSA:
    """Classic RSA: n = p*q, e*d = 1 (mod (p-1)(q-1)). The classic example is p=7, q=13, e=5 -> d=29."""

    def __init__(self, p, q, e):
        self.p, self.q, self.e = p, q, e
        self.n, phi = p * q, (p - 1) * (q - 1)
        if phi % e == 0 or _gcd(e, phi) != 1:
            raise ValueError("e must be coprime with (p-1)(q-1)")
        self.d = pow(e, -1, phi)

    @property
    def public(self):
        return self.e, self.n

    @property
    def private(self):
        return self.d, self.n

    def encrypt(self, m):
        if not 0 <= m < self.n:
            raise ValueError("message must be smaller than n")
        return pow(m, self.e, self.n)

    def decrypt(self, c):
        return pow(c, self.d, self.n)

    def sign(self, message: bytes):
        """Sign a hash of the message with the PRIVATE key (hash reduced mod n, which is only OK for a toy)."""
        h = int.from_bytes(hashlib.sha256(message).digest(), "big") % self.n
        return pow(h, self.d, self.n)

    def verify(self, message: bytes, signature):
        h = int.from_bytes(hashlib.sha256(message).digest(), "big") % self.n
        return pow(signature, self.e, self.n) == h


def _gcd(a, b):
    while b:
        a, b = b, a % b
    return a


# ---------------------------------------------------------------- symmetric
def xor_cipher(data: bytes, key: bytes) -> bytes:
    """Repeating-key XOR: the same call encrypts and decrypts (symmetric). Trivially breakable; it shows the idea."""
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def caesar(text, shift):
    return "".join(chr((ord(c) - 65 + shift) % 26 + 65) if c.isupper() else chr((ord(c) - 97 + shift) % 26 + 97) if c.islower() else c for c in text)


# ---------------------------------------------------------------- hashes, MACs, passwords
def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def mac(key: bytes, message: bytes) -> str:
    """Message authentication code (HMAC-SHA256): proves the message came from someone who knows the key and was not altered."""
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def store_password(password, salt=None, rounds=50_000):
    """Salted, slow hash. Returns (salt_hex, hash_hex); the password itself is never stored."""
    salt = salt if salt is not None else os.urandom(8)
    return salt.hex(), hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds).hex()


def check_password(password, salt_hex, hash_hex, rounds=50_000):
    return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), rounds).hex(), hash_hex)


# ---------------------------------------------------------------- program threat: stack smashing
class StackFrame:
    """The classic vulnerable C function, modelled byte for byte:

        void f(char *input) { char buf[N]; strcpy(buf, input); }      // no bounds check

    Layout, low address to high:  buf[N] | (canary, 4 bytes) | saved frame pointer (4) | return address (4)
    """
    GOOD_RETURN = 0x08048000

    def __init__(self, buf_size=8, canary=None):
        self.n, self.canary = buf_size, canary
        self.mem = bytearray(buf_size + (4 if canary is not None else 0) + 8)
        off = buf_size
        if canary is not None:
            self.mem[off:off + 4] = canary.to_bytes(4, "little")
            off += 4
        self.mem[off:off + 4] = (0x7FFF0000).to_bytes(4, "little")
        self.mem[off + 4:off + 8] = self.GOOD_RETURN.to_bytes(4, "little")
        self.ret_off = off + 4

    def strcpy(self, data: bytes):
        """Copy `data` (plus a NUL) into buf with no bounds check; bytes beyond buf overwrite whatever follows."""
        data = bytes(data) + b"\0"
        self.mem[:len(data)] = data[:len(self.mem)]
        ret = int.from_bytes(self.mem[self.ret_off:self.ret_off + 4], "little")
        canary_ok = self.canary is None or int.from_bytes(self.mem[self.n:self.n + 4], "little") == self.canary
        return {"copied": len(data), "overflow": max(0, len(data) - self.n), "return_address": ret, "hijacked": ret != self.GOOD_RETURN,
                "canary_intact": canary_ok, "smash_detected": not canary_ok}


def exploit_payload(buf_size, target, canary_bytes=None):
    """Bytes that fill the buffer, (optionally the canary), the saved frame pointer, then the attacker's return address."""
    pad = b"A" * buf_size + (canary_bytes if canary_bytes is not None else b"") + b"BBBB"
    return pad + target.to_bytes(4, "little")
