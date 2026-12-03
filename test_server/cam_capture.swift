import AVFoundation
import CoreImage
import Foundation

// Usage:
//   cam_capture --list
//   cam_capture --dual <uid0> <uid1> [--parallel]
// Outputs packets to stdout:
//   [1-byte slot (0 or 1)][4-byte big-endian uint32 length][JPEG bytes]

let args = CommandLine.arguments

if args.count >= 2 && args[1] == "--list" {
    let session = AVCaptureDevice.DiscoverySession(
        deviceTypes: [.external, .builtInWideAngleCamera, .continuityCamera],
        mediaType: .video,
        position: .unspecified
    )
    var list: [[String: Any]] = []
    for d in session.devices {
        list.append([
            "uid": d.uniqueID,
            "name": d.localizedName,
            "model": d.modelID,
            "is_usb": d.modelID.contains("UVC") || d.deviceType == .external,
            "connected": d.isConnected,
        ])
    }
    if let data = try? JSONSerialization.data(withJSONObject: list, options: []),
       let str = String(data: data, encoding: .utf8) {
        print(str)
    }
    exit(0)
}

guard args.count >= 4 && args[1] == "--dual" else {
    fputs("Usage: cam_capture --dual <uid0> <uid1> [--parallel]\n", stderr)
    exit(1)
}

let uid0 = args[2]
let uid1 = args[3]
let parallelMode = args.contains("--parallel")

let ciContext = CIContext(options: [.useSoftwareRenderer: false])
let colorSpace = CGColorSpaceCreateDeviceRGB()
let writeLock = NSLock()

func emitFrame(slot: UInt8, pixelBuffer: CVPixelBuffer) {
    let ciImage = CIImage(cvPixelBuffer: pixelBuffer)
    guard let jpeg = ciContext.jpegRepresentation(
        of: ciImage,
        colorSpace: colorSpace,
        options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: 0.78]
    ) else { return }

    var slotByte = slot
    var len = UInt32(jpeg.count).bigEndian
    var header = Data(capacity: 5)
    header.append(Data(bytes: &slotByte, count: 1))
    header.append(Data(bytes: &len, count: 4))

    writeLock.lock()
    defer { writeLock.unlock() }
    do {
        try FileHandle.standardOutput.write(contentsOf: header)
        try FileHandle.standardOutput.write(contentsOf: jpeg)
    } catch {
        exit(0)
    }
}

func makeSession(uid: String, delegate: AVCaptureVideoDataOutputSampleBufferDelegate, label: String) -> AVCaptureSession? {
    guard !uid.isEmpty, let dev = AVCaptureDevice(uniqueID: uid) else { return nil }
    let sess = AVCaptureSession()
    sess.beginConfiguration()
    if sess.canSetSessionPreset(.vga640x480) {
        sess.sessionPreset = .vga640x480
    }
    guard let inp = try? AVCaptureDeviceInput(device: dev), sess.canAddInput(inp) else { return nil }
    sess.addInput(inp)
    let out = AVCaptureVideoDataOutput()
    out.alwaysDiscardsLateVideoFrames = true
    out.setSampleBufferDelegate(delegate, queue: DispatchQueue(label: label))
    guard sess.canAddOutput(out) else { return nil }
    sess.addOutput(out)
    sess.commitConfiguration()
    return sess
}

if parallelMode {
    class ParallelDelegate: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
        let slot: UInt8
        init(_ slot: UInt8) { self.slot = slot }
        func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
            guard let pb = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
            emitFrame(slot: slot, pixelBuffer: pb)
        }
    }

    let d0 = ParallelDelegate(0)
    let d1 = ParallelDelegate(1)
    let s0 = makeSession(uid: uid0, delegate: d0, label: "cam.p0")
    let s1 = makeSession(uid: uid1, delegate: d1, label: "cam.p1")
    s0?.startRunning()
    s1?.startRunning()
    RunLoop.main.run()
} else {
    // Alternating mode: works 100% reliably even when both USB cams share one USB 2.0 Hub
    class MuxDelegate: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
        let slot: UInt8
        var sem = DispatchSemaphore(value: 0)
        var frames = 0
        var target = 2
        var capturedPB: CVPixelBuffer? = nil
        init(_ slot: UInt8) { self.slot = slot }
        func reset(_ t: Int) {
            frames = 0
            target = t
            capturedPB = nil
            sem = DispatchSemaphore(value: 0)
        }
        func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
            frames += 1
            if frames == target {
                capturedPB = CMSampleBufferGetImageBuffer(sampleBuffer)
                sem.signal()
            }
        }
    }

    let d0 = MuxDelegate(0)
    let d1 = MuxDelegate(1)
    let s0 = makeSession(uid: uid0, delegate: d0, label: "cam.m0")
    let s1 = makeSession(uid: uid1, delegate: d1, label: "cam.m1")

    let pairs: [(UInt8, AVCaptureSession?, MuxDelegate)] = [(0, s0, d0), (1, s1, d1)]
    while true {
        for (slot, sessOpt, del) in pairs {
            guard let sess = sessOpt else { continue }
            del.reset(2)
            sess.startRunning()
            let res = del.sem.wait(timeout: .now() + 2.0)
            let pb = del.capturedPB
            sess.stopRunning()
            if res == .success, let pb = pb {
                emitFrame(slot: slot, pixelBuffer: pb)
            }
        }
    }
}
