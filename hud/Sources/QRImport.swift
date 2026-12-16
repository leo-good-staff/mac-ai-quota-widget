import CoreGraphics
import Foundation
import ImageIO
import Vision

public struct TOTPProvisioning: Equatable, Sendable {
    public let secret: String
    public let label: String
    public let algorithm: String
    public let digits: Int
    public let period: Int

    public init(
        secret: String,
        label: String,
        algorithm: String = "SHA1",
        digits: Int = 6,
        period: Int = 30
    ) {
        self.secret = secret
        self.label = label
        self.algorithm = algorithm
        self.digits = digits
        self.period = period
    }
}

public enum QRImportError: Error, Equatable, LocalizedError, Sendable {
    case malformedURI
    case unsupportedScheme
    case unsupportedType
    case invalidLabel
    case invalidSecret
    case missingSecret
    case duplicateField(String)
    case invalidAlgorithm(String)
    case invalidDigits(String)
    case invalidPeriod(String)
    case invalidQRCodeImage
    case noQRCodeFound
    case multipleQRCodes
    case qrCodeWithoutText
    case visionFailure

    public var errorDescription: String? {
        switch self {
        case .malformedURI:
            return "二维码内容不是有效的认证链接。"
        case .unsupportedScheme:
            return "只支持 otpauth:// 认证链接。"
        case .unsupportedType:
            return "只支持基于时间的 totp 认证链接。"
        case .invalidLabel:
            return "认证链接缺少有效的账户标签。"
        case .invalidSecret:
            return "认证链接中的 Base32 密钥无效。"
        case .missingSecret:
            return "认证链接缺少 secret 密钥。"
        case .duplicateField(let field):
            return "认证链接包含重复字段：\(field)。"
        case .invalidAlgorithm:
            return "算法必须是 SHA1、SHA256 或 SHA512。"
        case .invalidDigits:
            return "验证码位数必须是 6 或 8。"
        case .invalidPeriod:
            return "验证码周期必须是正整数。"
        case .invalidQRCodeImage:
            return "无法读取二维码图片。"
        case .noQRCodeFound:
            return "图片中未找到二维码。"
        case .multipleQRCodes:
            return "图片中包含多个二维码，请只保留一个。"
        case .qrCodeWithoutText:
            return "二维码不包含可读取的文本。"
        case .visionFailure:
            return "二维码识别失败，请换用清晰的图片。"
        }
    }
}

public enum QRImport {
    private static let recognizedFields: Set<String> = [
        "secret", "issuer", "algorithm", "digits", "period"
    ]

    public static func load(from url: URL) throws -> TOTPProvisioning {
        let isSecurityScoped = url.startAccessingSecurityScopedResource()
        defer {
            if isSecurityScoped {
                url.stopAccessingSecurityScopedResource()
            }
        }

        guard
            let source = CGImageSourceCreateWithURL(url as CFURL, nil),
            let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
        else {
            throw QRImportError.invalidQRCodeImage
        }

        return try recognize(image)
    }

    static func recognize(_ image: CGImage) throws -> TOTPProvisioning {
        let request = VNDetectBarcodesRequest()
        request.symbologies = [.qr]

        do {
            try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
        } catch {
            throw QRImportError.visionFailure
        }

        let observations = request.results ?? []
        guard !observations.isEmpty else {
            throw QRImportError.noQRCodeFound
        }
        guard observations.count == 1 else {
            throw QRImportError.multipleQRCodes
        }
        guard let payloadString = observations[0].payloadStringValue else {
            throw QRImportError.qrCodeWithoutText
        }
        let payload = payloadString.trimmingCharacters(in: .whitespacesAndNewlines)
        guard
            !payload.isEmpty,
            !payload.unicodeScalars.contains(where: { $0.value == 0xFFFD })
        else {
            throw QRImportError.qrCodeWithoutText
        }

        return try parse(payload)
    }

    public static func parse(_ payload: String) throws -> TOTPProvisioning {
        let trimmedPayload = payload.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let components = URLComponents(string: trimmedPayload) else {
            throw QRImportError.malformedURI
        }
        guard components.scheme?.lowercased() == "otpauth" else {
            throw QRImportError.unsupportedScheme
        }
        guard components.host?.lowercased() == "totp" else {
            throw QRImportError.unsupportedType
        }
        guard
            components.user == nil,
            components.password == nil,
            components.port == nil,
            components.fragment == nil
        else {
            throw QRImportError.malformedURI
        }

        let encodedPath = components.percentEncodedPath
        guard
            encodedPath.hasPrefix("/"),
            !encodedPath.dropFirst().contains("/"),
            let decodedPath = String(encodedPath.dropFirst()).removingPercentEncoding
        else {
            throw QRImportError.malformedURI
        }

        let label = decodedPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !label.isEmpty else {
            throw QRImportError.invalidLabel
        }

        let queryItems = components.queryItems ?? []
        var values: [String: String] = [:]
        for item in queryItems {
            let normalizedName = item.name.lowercased()
            guard recognizedFields.contains(normalizedName) else {
                continue
            }
            guard values[normalizedName] == nil else {
                throw QRImportError.duplicateField(normalizedName)
            }
            values[normalizedName] = item.value ?? ""
        }

        guard let secretValue = values["secret"] else {
            throw QRImportError.missingSecret
        }
        let secret = secretValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !secret.isEmpty else {
            throw QRImportError.missingSecret
        }

        guard (try? TOTP.decodeBase32(secret)) != nil else {
            throw QRImportError.invalidSecret
        }

        let algorithm: String
        if let rawAlgorithm = values["algorithm"] {
            let value = rawAlgorithm.trimmingCharacters(in: .whitespacesAndNewlines)
            switch value.lowercased() {
            case "sha1":
                algorithm = "SHA1"
            case "sha256":
                algorithm = "SHA256"
            case "sha512":
                algorithm = "SHA512"
            default:
                throw QRImportError.invalidAlgorithm(value)
            }
        } else {
            algorithm = "SHA1"
        }

        let digits: Int
        if let rawDigits = values["digits"] {
            let value = rawDigits.trimmingCharacters(in: .whitespacesAndNewlines)
            guard isDecimal(value), let parsedDigits = Int(value),
                  parsedDigits == 6 || parsedDigits == 8 else {
                throw QRImportError.invalidDigits(value)
            }
            digits = parsedDigits
        } else {
            digits = 6
        }

        let period: Int
        if let rawPeriod = values["period"] {
            let value = rawPeriod.trimmingCharacters(in: .whitespacesAndNewlines)
            guard isDecimal(value), let parsedPeriod = Int(value), parsedPeriod > 0 else {
                throw QRImportError.invalidPeriod(value)
            }
            period = parsedPeriod
        } else {
            period = 30
        }

        return TOTPProvisioning(
            secret: secret,
            label: label,
            algorithm: algorithm,
            digits: digits,
            period: period
        )
    }

    private static func isDecimal(_ value: String) -> Bool {
        !value.isEmpty && value.utf8.allSatisfy { byte in
            byte >= 48 && byte <= 57
        }
    }
}
