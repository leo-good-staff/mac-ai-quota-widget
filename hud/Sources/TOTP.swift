import CryptoKit
import Foundation

public enum TOTPAlgorithm: String, CaseIterable, Sendable {
    case sha1 = "SHA1"
    case sha256 = "SHA256"
    case sha512 = "SHA512"
}

public struct TOTPConfiguration: Equatable, Sendable {
    public let algorithm: TOTPAlgorithm
    public let digits: Int
    public let period: Int

    public init(
        algorithm: TOTPAlgorithm = .sha1,
        digits: Int = 6,
        period: Int = 30
    ) {
        self.algorithm = algorithm
        self.digits = digits
        self.period = period
    }
}

public enum TOTPError: Error, Equatable {
    case emptyBase32
    case invalidBase32
    case emptySecret
    case unsupportedDigits(Int)
    case invalidPeriod(Int)
    case invalidTime
}

public enum TOTP {
    public static func decodeBase32(_ input: String) throws -> Data {
        let bytes = normalizedBase32Bytes(input)
        guard !bytes.isEmpty else {
            throw TOTPError.emptyBase32
        }

        let paddingStart = bytes.firstIndex(of: 0x3D) ?? bytes.endIndex
        let dataBytes = bytes[..<paddingStart]
        let paddingBytes = bytes[paddingStart...]

        guard !dataBytes.isEmpty else {
            throw TOTPError.invalidBase32
        }
        guard paddingBytes.allSatisfy({ $0 == 0x3D }) else {
            throw TOTPError.invalidBase32
        }

        let remainder = dataBytes.count % 8
        let validRemainders = [0, 2, 4, 5, 7]
        guard validRemainders.contains(remainder) else {
            throw TOTPError.invalidBase32
        }

        if !paddingBytes.isEmpty {
            let expectedPadding = remainder == 0 ? 0 : 8 - remainder
            guard
                paddingBytes.count == expectedPadding,
                bytes.count % 8 == 0
            else {
                throw TOTPError.invalidBase32
            }
        }

        var output: [UInt8] = []
        output.reserveCapacity(dataBytes.count * 5 / 8)
        var buffer: UInt32 = 0
        var bufferedBits = 0

        for byte in dataBytes {
            guard let value = base32Value(for: byte) else {
                throw TOTPError.invalidBase32
            }

            buffer = (buffer << 5) | UInt32(value)
            bufferedBits += 5

            if bufferedBits >= 8 {
                bufferedBits -= 8
                output.append(UInt8((buffer >> UInt32(bufferedBits)) & 0xFF))
                if bufferedBits == 0 {
                    buffer = 0
                } else {
                    buffer &= (UInt32(1) << UInt32(bufferedBits)) - 1
                }
            }
        }

        guard !output.isEmpty, buffer == 0 else {
            throw TOTPError.invalidBase32
        }
        return Data(output)
    }

    public static func generate(
        secret: Data,
        configuration: TOTPConfiguration,
        at date: Date
    ) throws -> String {
        guard !secret.isEmpty else {
            throw TOTPError.emptySecret
        }
        guard configuration.digits == 6 || configuration.digits == 8 else {
            throw TOTPError.unsupportedDigits(configuration.digits)
        }
        guard configuration.period > 0 else {
            throw TOTPError.invalidPeriod(configuration.period)
        }

        let timestamp = date.timeIntervalSince1970
        guard
            timestamp.isFinite,
            timestamp >= 0,
            timestamp < 18_446_744_073_709_551_616.0
        else {
            throw TOTPError.invalidTime
        }

        let counter = UInt64(timestamp.rounded(.down)) / UInt64(configuration.period)
        var bigEndianCounter = counter.bigEndian
        let counterData = withUnsafeBytes(of: &bigEndianCounter) { Data($0) }
        let digest = authenticationCode(
            for: counterData,
            secret: secret,
            algorithm: configuration.algorithm
        )

        guard digest.count >= 20, let lastByte = digest.last else {
            throw TOTPError.invalidBase32
        }
        let offset = Int(lastByte & 0x0F)
        guard offset + 4 <= digest.count else {
            throw TOTPError.invalidBase32
        }

        let truncated =
            (UInt32(digest[offset]) << 24)
            | (UInt32(digest[offset + 1]) << 16)
            | (UInt32(digest[offset + 2]) << 8)
            | UInt32(digest[offset + 3])
        let binaryCode = truncated & 0x7FFF_FFFF
        let modulus: UInt32 = configuration.digits == 6 ? 1_000_000 : 100_000_000
        let code = binaryCode % modulus
        return String(format: "%0\(configuration.digits)u", code)
    }

    private static func normalizedBase32Bytes(_ input: String) -> [UInt8] {
        var output: [UInt8] = []
        output.reserveCapacity(input.utf8.count)

        for scalar in input.unicodeScalars {
            if CharacterSet.whitespacesAndNewlines.contains(scalar) {
                continue
            }

            var value = scalar.value
            if value >= 0x61, value <= 0x7A {
                value -= 0x20
            }
            guard value <= UInt8.max else {
                return []
            }
            output.append(UInt8(value))
        }
        return output
    }

    private static func base32Value(for byte: UInt8) -> UInt8? {
        switch byte {
        case 0x41...0x5A:
            return byte - 0x41
        case 0x32...0x37:
            return byte - 0x32 + 26
        default:
            return nil
        }
    }

    private static func authenticationCode(
        for message: Data,
        secret: Data,
        algorithm: TOTPAlgorithm
    ) -> Data {
        let key = SymmetricKey(data: secret)
        switch algorithm {
        case .sha1:
            return Data(HMAC<Insecure.SHA1>.authenticationCode(for: message, using: key))
        case .sha256:
            return Data(HMAC<SHA256>.authenticationCode(for: message, using: key))
        case .sha512:
            return Data(HMAC<SHA512>.authenticationCode(for: message, using: key))
        }
    }
}
