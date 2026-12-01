# frozen_string_literal: true

# Filename-compatible entry point for callers that refer to the handover
# strategy under the "shift handover" name. The implementation and the
# `Kafka::ShiftHandoverAssignmentStrategy` alias live in
# `kafka/handover_assignment_strategy`.
require "kafka/handover_assignment_strategy"
