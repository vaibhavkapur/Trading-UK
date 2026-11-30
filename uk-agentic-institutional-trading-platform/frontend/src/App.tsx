import { Navigate, Route, Routes } from 'react-router-dom';
import { useSession } from './auth/SessionContext';
import { Shell } from './components/Shell';
import { EmptyState, PageHeader } from './components/ui';
import { AnnouncerProvider } from './lib/Announcer';
import { SystemProvider } from './lib/SystemContext';
import { AuditTrail, EvidencePackageView } from './modules/Audit';
import { BrokerManagement } from './modules/Brokers';
import { ComplianceCentre, ProposalReview } from './modules/Compliance';
import { Copilot } from './modules/Copilot';
import { CommoditiesDesk, FixedIncomeDesk, FxDesk, OptionsAnalytics } from './modules/Desks';
import { ExecutionAnalytics } from './modules/ExecutionAnalytics';
import { MarketOverview } from './modules/MarketOverview';
import { PortfolioManager } from './modules/Portfolio';
import { RiskDashboard } from './modules/RiskDashboard';
import { SignIn } from './modules/SignIn';
import { StrategyLab } from './modules/StrategyLab';
import { MarketSurveillance } from './modules/Surveillance';
import { TradingTerminal } from './modules/TradingTerminal';

function NotFound() {
  return (
    <>
      <PageHeader title="Page not found" />
      <EmptyState title="There is no module at this address.">Use the module navigation on the left.</EmptyState>
    </>
  );
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/market" replace />} />
      <Route path="/market" element={<MarketOverview />} />
      <Route path="/trading" element={<TradingTerminal />} />
      <Route path="/copilot" element={<Copilot />} />
      <Route path="/strategy-lab" element={<StrategyLab />} />
      <Route path="/portfolio" element={<PortfolioManager />} />
      <Route path="/options" element={<OptionsAnalytics />} />
      <Route path="/fixed-income" element={<FixedIncomeDesk />} />
      <Route path="/fx" element={<FxDesk />} />
      <Route path="/commodities" element={<CommoditiesDesk />} />
      <Route path="/execution" element={<ExecutionAnalytics />} />
      <Route path="/risk" element={<RiskDashboard />} />
      <Route path="/compliance" element={<ComplianceCentre />} />
      <Route path="/compliance/proposals/:proposalId" element={<ProposalReview />} />
      <Route path="/surveillance" element={<MarketSurveillance />} />
      <Route path="/brokers" element={<BrokerManagement />} />
      <Route path="/audit" element={<AuditTrail />} />
      <Route path="/audit/evidence/:workflowId" element={<EvidencePackageView />} />
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}

/** The signed-in terminal: persistent shell around the routed modules. Remounts modules when the identity changes. */
export function App() {
  const { session } = useSession();
  return (
    <AnnouncerProvider>
      <SystemProvider>
        {session ? (
          <Shell>
            <AppRoutes key={session.user_id} />
          </Shell>
        ) : <SignIn />}
      </SystemProvider>
    </AnnouncerProvider>
  );
}
