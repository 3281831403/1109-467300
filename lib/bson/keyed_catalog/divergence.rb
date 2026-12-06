# frozen_string_literal: true

# Copyright (C) 2026-present MongoDB Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

module BSON
  class KeyedCatalog
    # The result of a resume attempt when the read prefix of a marker does
    # not match the current version.
    #
    # A divergence only reports the first mismatching ordered line: what the
    # marker recorded in the old version and what the new version has at that
    # line. The marker itself is returned untouched so the reader can resume
    # against the old version instead.
    class Divergence
      # @return [ Marker ] The marker that failed to match the new version.
      attr_reader :marker

      # @return [ Integer ] The 1-based ordered line of the first mismatch.
      attr_reader :position

      # @return [ Marker::Entry ] What the old version recorded at the line.
      attr_reader :expected

      # @return [ Row, nil ] What the new version has at the line, or nil if
      #   the new version ends before the read prefix does.
      attr_reader :actual

      # @return [ Object ] The new version that failed to match.
      attr_reader :current_version

      # @param marker [ Marker ] The marker presented for resuming.
      # @param current_version [ Object ] The new version that failed.
      # @param position [ Integer ] The first mismatching ordered line.
      # @param expected [ Marker::Entry ] The old version's record.
      # @param actual [ Row, nil ] The new version's row at that line.
      def initialize(marker, current_version, position, expected, actual)
        @marker = marker
        @current_version = current_version
        @position = position
        @expected = expected
        @actual = actual
      end

      # @return [ true ] Always true for a divergence result.
      def diverged?
        true
      end

      # @return [ Object ] The version the marker was issued for.
      def marker_version
        @marker.version
      end
    end
  end
end
