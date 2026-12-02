import Foundation
import Network

// One connected unicast socket: replies return to its ephemeral source port.
// All methods/callbacks execute on the same serial queue as ARSessionDelegate.
final class UDPTransport {
    private let queue: DispatchQueue
    private var connection: NWConnection?
    private var host = ""
    private var reconnectPending = false
    var onMessage: (([String: Any], Double) -> Void)?
    var onState: ((String) -> Void)?
    var sent = 0
    private var inFlight = 0

    init(queue: DispatchQueue) { self.queue = queue }
    func connect(host: String) {
        self.host = host
        connection?.cancel()
        inFlight = 0  // the old socket's pending sends no longer count
        let c = NWConnection(host: NWEndpoint.Host(host), port: 5008, using: .udp)
        connection = c
        c.stateUpdateHandler = { [weak self, weak c] state in
            guard let self, let c, self.connection === c else { return }
            self.onState?(String(describing: state))
            if case .failed = state { self.reconnect() }
        }
        c.start(queue: queue)
        receive(c)
    }
    // While the relay is down (e.g. restarted by a TV deploy) the TV answers "port unreachable" and
    // the socket fails for good: start a fresh one a second later, and keep trying until the relay is back.
    private func reconnect() {
        guard !reconnectPending else { return }
        reconnectPending = true
        queue.asyncAfter(deadline: .now() + 1) { [weak self] in
            guard let self else { return }
            self.reconnectPending = false
            self.connect(host: self.host)
        }
    }
    private func receive(_ c: NWConnection) {
        c.receiveMessage { [weak self, weak c] data, _, _, error in
            guard let self, let c, self.connection === c else { return }
            let received = ProcessInfo.processInfo.systemUptime
            if let data, data.count < 1200,
               let p = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                self.onMessage?(p, received)
            }
            if error == nil { self.receive(c) }
            else { self.onState?("Receive error: \(error!) — reconnecting"); self.reconnect() }
        }
    }
    @discardableResult func send(_ packet: [String: Any]) -> Bool {
        guard let c = connection, inFlight < 4,
              JSONSerialization.isValidJSONObject(packet),
              let data = try? JSONSerialization.data(withJSONObject: packet), data.count < 1200 else { return false }
        inFlight += 1
        c.send(content: data, completion: .contentProcessed { [weak self, weak c] error in
            guard let self, let c, self.connection === c else { return }
            self.inFlight -= 1
            if error == nil { self.sent += 1 }
            else { self.onState?("Send error: \(error!) — reconnecting"); self.reconnect() }
        })
        return true
    }
}
