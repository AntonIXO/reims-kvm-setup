import Metal

func check() throws {
    guard let device = MTLCreateSystemDefaultDevice(),
          let queue = device.makeCommandQueue(),
          let data = device.makeBuffer(length: 16 * MemoryLayout<UInt32>.stride, options: .storageModeShared),
          let command = queue.makeCommandBuffer(),
          let encoder = command.makeComputeCommandEncoder() else { fatalError("No usable Metal device or command queue") }
    let source = """
    #include <metal_stdlib>
    using namespace metal;
    kernel void reims_verify(device uint *values [[buffer(0)]], uint i [[thread_position_in_grid]]) {
        values[i] = (i + 3) * (i + 3) + 17;
    }
    """
    let library = try device.makeLibrary(source: source, options: nil)
    guard let shader = library.makeFunction(name: "reims_verify") else { fatalError("Missing kernel") }
    let pipeline = try device.makeComputePipelineState(function: shader)
    encoder.setComputePipelineState(pipeline)
    encoder.setBuffer(data, offset: 0, index: 0)
    encoder.dispatchThreadgroups(MTLSize(width: 1, height: 1, depth: 1),
                                 threadsPerThreadgroup: MTLSize(width: 16, height: 1, depth: 1))
    encoder.endEncoding()
    command.commit()
    command.waitUntilCompleted()
    guard command.status == .completed else { fatalError("Metal command failed: \(String(describing: command.error))") }
    let words = data.contents().bindMemory(to: UInt32.self, capacity: 16)
    let result = Array(UnsafeBufferPointer(start: words, count: 16))
    let expected: [UInt32] = (0..<16).map { index in
        let offset = UInt32(index) + 3
        return offset * offset + 17
    }
    precondition(result == expected, "GPU results mismatch: \(result)")
    print("Metal device: \(device.name)")
    print("Metal compute: PASS (\(result.count) verified values)")
}

try check()
