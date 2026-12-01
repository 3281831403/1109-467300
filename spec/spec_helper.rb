require 'creek'
require 'pry'
require 'time'
require 'tmpdir'

Dir[File.join(__dir__, 'support', '**', '*.rb')].sort.each { |file| require file }

RSpec.configure do |config|
  config.filter_run_excluding remote: true
end
